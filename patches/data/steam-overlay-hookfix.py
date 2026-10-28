#!/usr/bin/env python3
r"""
steam-overlay-hookfix.py -- make DXVK's dxgi.dll hookable by the Steam overlay.

THE BUG
-------
GameOverlayRenderer64.dll installs its DXGI hooks by inline-patching the first
bytes of each target function with a 5-byte `jmp rel32`, after copying those
bytes into a trampoline.  To do that it must length-decode the prologue, and its
length disassembler only understands the instruction forms MSVC emits.

DXVK is built with GCC/Clang, and exactly one function in dxgi.dll --
`DxgiFactory::CreateSwapChainForHwnd`, i.e. IDXGIFactory2 vtable slot 15 --
begins with a frame-pointer prologue followed by an rbp-relative load:

    55              push rbp
    48 89 e5        mov  rbp, rsp
    48 8b 45 40     mov  rax, [rbp+0x40]     <-- engine cannot decode this
    48 85 c0        test rax, rax
    74 23           je   +0x23
    48 c7 00 ...    mov  qword [rax], 0

`mov r64,[rbp+disp8]` (ModRM mod=01, rm=101) essentially never appears in MSVC
x86-64 code, which omits frame pointers and addresses locals through rsp+SIB.
The engine therefore stops after 4 decoded bytes, one short of the 5 it needs,
logs

    Unknown opcodes for AMD64 at 4 bytes: 55 48 89 E5 48 8B 45 40 ...,
        module=dxgi.dll,IDXGIFactory2_CreateSwapChainForHWND

and leaves the function unhooked.  CreateSwapChainForHwnd is the entry point
every modern D3D10/11/12 title uses, so no swapchain is ever wrapped, Present is
never intercepted, and no renderer is created -- the overlay silently never
draws.  (D3D9 titles are unaffected: they never touch DXGI.)

THE FIX
-------
Rewrite the first 20 bytes in place so that the first five bytes are decodable,
without changing the function's length, its branch targets, or its semantics:

    55              push rbp            <- unchanged, keeps PUSH_NONVOL at 1
    90              nop                 <- the one byte we need
    48 89 e5        mov  rbp, rsp          (5 decodable bytes reached here)
    48 8b 45 40     mov  rax, [rbp+0x40]
    48 85 c0        test rax, rax
    74 22           je   +0x22             (retargeted: same destination)
    45 31 d2        xor  r10d, r10d        \  together these replace the 7-byte
    4c 89 10        mov  qword [rax], r10  /  `mov qword [rax],0`, saving 1 byte

r10 is volatile under the Win64 ABI and is not an argument register, so
clobbering it before the function's tail call is safe.  The byte saved by the
xor/mov pair pays for the inserted nop, so everything after offset 20 is
untouched and the function keeps its original length.

The UNWIND_INFO is corrected too: `mov rbp,rsp` now ends one byte later, so
SizeOfProlog and the SET_FPREG code offset both go 4 -> 5.  The record is
verified to belong to this function alone before it is touched.

USAGE
-----
    steam-overlay-hookfix.py <path-to-dxgi.dll> [more.dll ...]
    steam-overlay-hookfix.py --check <path>      # report only, do not write

A .orig backup is made beside each file, and re-running is a no-op.

The verifier resolves the actual IDXGIFactory2 vtable entry through MinGW RTTI.
This matters for DXVK Sarek, whose target already begins with five ordinary push
instructions even though an unrelated helper has the rbp-relative pattern.
Checking only for that byte pattern incorrectly reported Sarek as unpatchable.
"""
import argparse
import os
import shutil
import stat
import struct
import sys

try:
    import pefile
except ImportError:
    pefile = None

# The exact 20 bytes we expect to find, with the rbp displacement and the je
# displacement left as wildcards.
ORIG_LEN = 20
PROLOGUE = bytes.fromhex('554889e5488b45')          # push rbp; mov rbp,rsp; mov rax,[rbp+d8]

PATCHED_PROLOGUE = bytes.fromhex('5590 4889e5'.replace(' ', ''))
HOOKABLE_PROLOGUES = (
    PATCHED_PROLOGUE,
    bytes.fromhex('0f1f440008'),
    bytes.fromhex('9090909090'),
    bytes.fromhex('5541545756'),
)
DXGI_FACTORY_TYPE = b'N4dxvk11DxgiFactoryE\0'
CREATE_SWAPCHAIN_FOR_HWND_SLOT = 15


def build_patch(orig: bytes) -> bytes | None:
    """Return the 20 replacement bytes for a matching original window, or None."""
    if len(orig) < ORIG_LEN or not orig.startswith(PROLOGUE):
        return None
    disp = orig[7]                                   # rbp displacement of the load
    if orig[8:11] != bytes.fromhex('4885c0'):        # test rax, rax
        return None
    if orig[11] != 0x74:                             # je rel8
        return None
    je_rel = orig[12]
    if orig[13:20] != bytes.fromhex('48c70000000000'):   # mov qword [rax], 0
        return None
    # je currently sits at offset 11 (next insn at 13); after the patch it sits
    # at offset 12 (next insn at 14). Same destination => rel8 shrinks by one.
    new_rel = je_rel - 1
    if not 0 <= new_rel <= 0x7f:
        return None
    out = (b'\x55'                       # push rbp
           b'\x90'                       # nop
           b'\x48\x89\xe5'               # mov rbp, rsp
           + b'\x48\x8b\x45' + bytes([disp])   # mov rax, [rbp+disp]
           + b'\x48\x85\xc0'             # test rax, rax
           + b'\x74' + bytes([new_rel])  # je   (same target)
           + b'\x45\x31\xd2'             # xor  r10d, r10d
           + b'\x4c\x89\x10')            # mov  qword [rax], r10
    if len(out) != ORIG_LEN:
        raise RuntimeError(f"internal patch length is {len(out)}, expected {ORIG_LEN}")
    return out


def raw_of(pe, rva):
    for s in pe.sections:
        if s.VirtualAddress <= rva < s.VirtualAddress + s.Misc_VirtualSize:
            return s.PointerToRawData + (rva - s.VirtualAddress)
    return None


def _occurrences(data, needle):
    start = 0
    while True:
        offset = data.find(needle, start)
        if offset < 0:
            return
        yield offset
        start = offset + 1


def _factory_typeinfo_rvas(pe, data, image_base):
    for name_offset in _occurrences(data, DXGI_FACTORY_TYPE):
        name_rva = pe.get_rva_from_offset(name_offset)
        name_pointer = struct.pack('<Q', image_base + name_rva)
        for pointer_offset in _occurrences(data, name_pointer):
            typeinfo_offset = pointer_offset - 8
            if typeinfo_offset >= 0:
                yield pe.get_rva_from_offset(typeinfo_offset)


def _factory_vtable_offsets(pe, data, image_base):
    for typeinfo_rva in _factory_typeinfo_rvas(pe, data, image_base):
        typeinfo_pointer = struct.pack('<Q', image_base + typeinfo_rva)
        yield from _occurrences(data, typeinfo_pointer)


def find_factory_hwnd_entry(pe, data: bytearray) -> int | None:
    """Find DxgiFactory's IDXGIFactory2 slot through MinGW RTTI metadata."""
    image_base = pe.OPTIONAL_HEADER.ImageBase
    image_end = image_base + pe.OPTIONAL_HEADER.SizeOfImage
    function_rvas = {
        item.struct.BeginAddress
        for item in getattr(pe, 'DIRECTORY_ENTRY_EXCEPTION', [])
    }
    for metadata_offset in _factory_vtable_offsets(pe, data, image_base):
        if metadata_offset < 8:
            continue
        offset_to_top = struct.unpack_from('<Q', data, metadata_offset - 8)[0]
        slot_offset = metadata_offset + 8 + CREATE_SWAPCHAIN_FOR_HWND_SLOT * 8
        if offset_to_top != 0 or slot_offset + 8 > len(data):
            continue
        function_va = struct.unpack_from('<Q', data, slot_offset)[0]
        if not image_base <= function_va < image_end:
            continue
        function_rva = function_va - image_base
        if function_rva in function_rvas:
            return function_rva
    return None


def hookable_prologue(window):
    return any(window.startswith(prologue) for prologue in HOOKABLE_PROLOGUES)


def _classify_candidates(pe, data, candidates, factory_rva):
    """Sort candidate functions into (patchable, already-done, unhandled)."""
    targets, already, unhandled = [], [], []
    for f in candidates:
        rva = f.struct.BeginAddress
        off = raw_of(pe, rva)
        if off is None:
            continue
        win = bytes(data[off:off + ORIG_LEN])
        if hookable_prologue(win):
            already.append(rva)
            continue
        if not win.startswith(PROLOGUE):
            if factory_rva is not None:
                unhandled.append((rva, win.hex(' ')))
            continue
        patch = build_patch(win)
        if patch is None:
            unhandled.append((rva, win.hex(' ')))
        else:
            targets.append((rva, off, win, patch, f.struct.UnwindData))
    return targets, already, unhandled


def patch_overlay_dll(path: str, check_only: bool) -> bool:
    pe = pefile.PE(path, fast_load=True)
    pe.parse_data_directories(
        directories=[pefile.DIRECTORY_ENTRY['IMAGE_DIRECTORY_ENTRY_EXCEPTION']])
    data = bytearray(pe.__data__)
    funcs = getattr(pe, 'DIRECTORY_ENTRY_EXCEPTION', [])
    factory_rva = find_factory_hwnd_entry(pe, data)
    candidates = (
        [item for item in funcs if item.struct.BeginAddress == factory_rva]
        if factory_rva is not None else funcs
    )

    targets, already, unhandled = _classify_candidates(
        pe, data, candidates, factory_rva)

    print(f"\n{path}")
    print(f"  functions: {len(funcs)}   already patched: {len(already)}   "
          f"to patch: {len(targets)}   unhandled shape: {len(unhandled)}")
    for rva, w in unhandled:
        print(f"    !! rva 0x{rva:06x} has an unsupported entry shape: {w}")
    if not targets:
        print("  nothing to do." if not unhandled else
              "  nothing patched -- unhandled shapes need a hand-written rewrite.")
        return bool(unhandled)

    for rva, off, win, patch, unwind_rva in targets:
        print(f"  rva 0x{rva:06x}")
        print(f"    before: {win.hex(' ')}")
        print(f"    after : {patch.hex(' ')}")
        # unwind fixup, only if this record is ours alone
        sharers = [g.struct.BeginAddress for g in funcs
                   if g.struct.UnwindData == unwind_rva]
        uoff = raw_of(pe, unwind_rva)
        if len(sharers) != 1:
            print(f"    !! UNWIND_INFO 0x{unwind_rva:x} shared with "
                  f"{len(sharers)} functions -- refusing to patch this one")
            continue
        if data[uoff + 1] != 4 or data[uoff + 4] != 4:
            print(f"    !! unexpected UNWIND_INFO (SizeOfProlog={data[uoff+1]}, "
                  f"code[0].off={data[uoff+4]}) -- refusing")
            continue
        if not check_only:
            data[off:off + ORIG_LEN] = patch
            data[uoff + 1] = 5          # SizeOfProlog 4 -> 5
            data[uoff + 4] = 5          # SET_FPREG CodeOffset 4 -> 5
        print("    unwind: SizeOfProlog 4->5, SET_FPREG offset 4->5")

    if check_only:
        print("  --check given, nothing written.")
        return False

    # Never clobber an existing .orig: it is the pristine base. A second run
    # after a partial failure would otherwise overwrite it with a patched file.
    if not os.path.exists(path + '.orig'):
        shutil.copy2(path, path + '.orig')
    out = pefile.PE(data=bytes(data), fast_load=True)
    out.OPTIONAL_HEADER.CheckSum = out.generate_checksum()
    # Proton ships these read-only (r-xr-xr-x); restore the original mode after.
    mode = os.stat(path).st_mode
    os.chmod(path, mode | stat.S_IWUSR)
    try:
        out.write(path)
    finally:
        os.chmod(path, mode)
    print(f"  written (backup at {path}.orig)")
    return False


def main() -> int:
    if pefile is None:
        print("need pefile: pip install --user pefile", file=sys.stderr)
        return 2
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('files', nargs='+')
    ap.add_argument('--check', action='store_true',
                    help='report what would change without writing')
    a = ap.parse_args()
    unhandled = False
    for f in a.files:
        try:
            unhandled |= patch_overlay_dll(f, a.check)
        except Exception as e:
            print(f"{f}: ERROR {e}")
            unhandled = True
    return 1 if unhandled else 0


if __name__ == '__main__':
    sys.exit(main())
