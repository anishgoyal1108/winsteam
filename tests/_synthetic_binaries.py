"""Minimal ELF and PE builders for the Wine ABI fingerprint tests.

winsteam_compat.py reads two things out of a Proton tree: the .dynsym tables of
the unix libraries, and the export table of win32u.dll with the syscall number
each stub carries. Both are small, fixed-layout structures, so a whole tree can
be assembled here in a few hundred bytes per file. That keeps the tests honest
about the parsing -- they run the real reader over real headers -- without
needing a 320 MB release on disk or in CI.
"""

import struct

SHT_SYMTAB = 2
SHT_STRTAB = 3
SHT_DYNSYM = 11

STB_GLOBAL = 1
STT_FUNC = 2


def build_elf_so(defined=(), undefined=()) -> bytes:
    """An ELF64 shared object whose .dynsym says exactly this.

    Nothing else about it is valid -- there is no code, no program header and
    no relocation -- because nothing else is read.
    """
    names = [""] + list(defined) + list(undefined)
    offsets = {}
    dynstr = bytearray(b"\0")
    for name in names[1:]:
        offsets[name] = len(dynstr)
        dynstr += name.encode() + b"\0"

    symbols = bytearray(struct.pack("<IBBHQQ", 0, 0, 0, 0, 0, 0))  # null entry
    info = (STB_GLOBAL << 4) | STT_FUNC
    for name in defined:
        symbols += struct.pack("<IBBHQQ", offsets[name], info, 0, 1, 0x1000, 8)
    for name in undefined:
        symbols += struct.pack("<IBBHQQ", offsets[name], info, 0, 0, 0, 0)

    shstrtab = bytearray(b"\0")
    section_names = {}
    for name in (".dynsym", ".dynstr", ".shstrtab"):
        section_names[name] = len(shstrtab)
        shstrtab += name.encode() + b"\0"

    ehsize = 64
    shentsize = 64
    body = bytes(symbols) + bytes(dynstr) + bytes(shstrtab)
    dynsym_off = ehsize
    dynstr_off = dynsym_off + len(symbols)
    shstrtab_off = dynstr_off + len(dynstr)
    shoff = shstrtab_off + len(shstrtab)

    def section(name_off, typ, off, size, link=0, entsize=0):
        return struct.pack("<IIQQQQIIQQ", name_off, typ, 0, 0, off, size,
                           link, 0, 1, entsize)

    sections = b"".join([
        section(0, 0, 0, 0),
        section(section_names[".dynsym"], SHT_DYNSYM, dynsym_off, len(symbols),
                link=2, entsize=24),
        section(section_names[".dynstr"], SHT_STRTAB, dynstr_off, len(dynstr)),
        section(section_names[".shstrtab"], SHT_STRTAB, shstrtab_off,
                len(shstrtab)),
    ])

    header = bytearray(ehsize)
    header[0:4] = b"\x7fELF"
    header[4] = 2      # ELFCLASS64
    header[5] = 1      # ELFDATA2LSB
    header[6] = 1      # EV_CURRENT
    struct.pack_into("<HHI", header, 0x10, 3, 0x3E, 1)  # ET_DYN, x86-64
    struct.pack_into("<Q", header, 0x28, shoff)
    struct.pack_into("<HHHHHH", header, 0x34, 0, 0, 0, shentsize, 4, 3)
    return bytes(header) + body + sections


def build_syscall_dll(entries, dll_name="win32u.dll") -> bytes:
    """A PE32+ whose exports are syscall stubs.

    entries: sequence of (name, syscall_number). Each export points at the
    `mov r10, rcx; mov eax, imm32; syscall; ret` shape the real win32u.dll
    uses, because the immediate in that stub is the number the fingerprint
    reads.
    """
    entries = sorted(entries)
    file_align = 0x200
    sect_align = 0x1000
    text_rva = 0x1000

    stub_size = 16
    stubs = bytearray()
    stub_rvas = []
    for _name, number in entries:
        stub_rvas.append(text_rva + len(stubs))
        stub = b"\x4c\x8b\xd1" + b"\xb8" + struct.pack("<I", number)
        stub += b"\x0f\x05\xc3"
        stubs += stub.ljust(stub_size, b"\x90")

    count = len(entries)
    export_rva = text_rva + len(stubs)
    directory_size = 40
    functions_rva = export_rva + directory_size
    names_rva = functions_rva + 4 * count
    ordinals_rva = names_rva + 4 * count
    strings_rva = ordinals_rva + 2 * count

    strings = bytearray()
    name_rvas = []
    for name, _number in entries:
        name_rvas.append(strings_rva + len(strings))
        strings += name.encode() + b"\0"
    dll_name_rva = strings_rva + len(strings)
    strings += dll_name.encode() + b"\0"

    export = struct.pack("<IIHHIIIIIII",
                         0, 0, 0, 0, dll_name_rva, 1, count, count,
                         functions_rva, names_rva, ordinals_rva)
    export += b"".join(struct.pack("<I", rva) for rva in stub_rvas)
    export += b"".join(struct.pack("<I", rva) for rva in name_rvas)
    export += b"".join(struct.pack("<H", i) for i in range(count))
    export += bytes(strings)

    text = bytes(stubs) + export
    export_size = len(export)

    def align(n, a):
        return ((n + a - 1) // a) * a

    headers_raw = 0x400
    text_raw_size = align(len(text), file_align)
    size_of_image = align(text_rva + len(text), sect_align)

    dos = bytearray(0x40)
    dos[0:2] = b"MZ"
    struct.pack_into("<I", dos, 0x3C, 0x40)

    opt_size = 240
    coff = struct.pack("<IHHIIIHH", 0x00004550, 0x8664, 1, 0, 0, 0, opt_size,
                       0x2022)

    data_dirs = [(0, 0)] * 16
    data_dirs[0] = (export_rva, export_size)
    opt = struct.pack("<HBBIIIII", 0x20B, 14, 0, text_raw_size, 0, 0,
                      text_rva, text_rva)
    opt += struct.pack("<Q", 0x180000000)
    opt += struct.pack("<IIHHHHHHIIIIHHQQQQII",
                       sect_align, file_align, 6, 0, 0, 0, 6, 0,
                       0, size_of_image, headers_raw, 0, 3, 0x8160,
                       0x100000, 0x1000, 0x100000, 0x1000, 0, 16)
    opt += b"".join(struct.pack("<II", a, b) for a, b in data_dirs)

    section = struct.pack("<8sIIIIIIHHI", b".text", len(text), text_rva,
                          text_raw_size, headers_raw, 0, 0, 0, 0, 0x60000020)

    head = bytes(dos) + coff + opt + section
    assert len(head) <= headers_raw, len(head)
    return head.ljust(headers_raw, b"\0") + text.ljust(text_raw_size, b"\0")
