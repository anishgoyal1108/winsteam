"""Minimal PE32+ builder for overlay-hookfix tests.

Assembles a 64-bit PE with a .text section and a .pdata exception directory so
the DLL-walking half of steam-overlay-hookfix.py can be exercised without a real
DXVK dxgi.dll on disk.
"""

import struct

def build_pe(text_bytes, pdata_records, unwind_blobs, image_base=0x140000000):
    """Minimal PE32+ with a .text section and a .pdata exception directory.

    pdata_records: list of (begin_rva, end_rva, unwind_rva).
    unwind_blobs: dict of unwind_rva -> bytes, placed in .text.
    """
    file_align = 0x200
    sect_align = 0x1000

    text_rva = 0x1000
    text = bytearray(text_bytes)
    for urva, blob in unwind_blobs.items():
        off = urva - text_rva
        text[off:off + len(blob)] = blob
    text_size = len(text)

    pdata_rva = text_rva + ((text_size + sect_align - 1) // sect_align) * sect_align
    pdata = b"".join(struct.pack("<III", b, e, u) for b, e, u in pdata_records)
    pdata_size = len(pdata)

    def align(n, a):
        return ((n + a - 1) // a) * a

    text_raw_size = align(text_size, file_align)
    pdata_raw_size = align(pdata_size, file_align)

    num_sections = 2
    opt_size = 240
    headers_raw = align(0x400, file_align)
    text_raw_ptr = headers_raw
    pdata_raw_ptr = text_raw_ptr + text_raw_size

    size_of_image = align(pdata_rva + pdata_size, sect_align)

    dos = bytearray(0x40)
    dos[0:2] = b"MZ"
    struct.pack_into("<I", dos, 0x3c, 0x40)

    coff = struct.pack("<IHHIIIHH",
        0x00004550, 0x8664, num_sections, 0, 0, 0, opt_size, 0x2022)

    data_dirs = [(0, 0)] * 16
    data_dirs[3] = (pdata_rva, pdata_size)  # exception directory
    opt = struct.pack("<HBBIIIII",
        0x20b, 14, 0, text_raw_size, pdata_raw_size, 0, 0x1000, 0x1000)
    opt += struct.pack("<Q", image_base)
    opt += struct.pack("<IIHHHHHHIIIIHHQQQQII",
        sect_align, file_align, 6, 0, 0, 0, 6, 0,
        0, size_of_image, headers_raw, 0, 3, 0x8160,
        0x100000, 0x1000, 0x100000, 0x1000, 0, 16)
    opt += b"".join(struct.pack("<II", a, b) for a, b in data_dirs)
    opt = opt[:opt_size].ljust(opt_size, b"\0")

    def section(name, vsize, vaddr, rawsize, rawptr, chars):
        return struct.pack("<8sIIIIIIHHI",
            name, vsize, vaddr, rawsize, rawptr, 0, 0, 0, 0, chars)

    sections = (
        section(b".text", text_size, text_rva, text_raw_size, text_raw_ptr, 0x60000020)
        + section(b".pdata", pdata_size, pdata_rva, pdata_raw_size, pdata_raw_ptr, 0x40000040)
    )

    out = bytearray()
    out += dos
    out += coff
    out += opt
    out += sections
    out = out.ljust(headers_raw, b"\0")
    out += bytes(text).ljust(text_raw_size, b"\0")
    out += pdata.ljust(pdata_raw_size, b"\0")
    return bytes(out)
