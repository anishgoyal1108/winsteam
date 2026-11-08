#!/usr/bin/env python3
"""Make Proton install D7VK's matching 32-bit D3D9 backend."""

import ast
import os
import sys
from pathlib import Path


MARKER = "# WinSteam: keep D7VK and its D3D9 backend from the same build"
DDRAW_COPY = '''                    try_copy(g_proton.arch_pe_dir("wine/" + d7vk_path, True) + "ddraw.dll", "drive_c/windows/syswow64",
                            prefix=self.prefix_dir, track_file=tracked_files, link_debug=True, optional=optional)
'''
# optional=False, not the loop-leftover `optional` the surrounding block uses:
# that variable is True after the vkd3d loop, and a missing d3d9.dll would then
# pair D7VK's ddraw with DXVK's d3d9 and fail far away with a misleading error.
D3D9_COPY = '''                    try_copy(g_proton.arch_pe_dir("wine/" + d7vk_path, True) + "d3d9.dll", "drive_c/windows/syswow64",
                            prefix=self.prefix_dir, track_file=tracked_files, link_debug=True, optional=False)
'''
# A Proton that grows its own copy would write it the way the ddraw line is
# written; recognise that form too so we take it over instead of duplicating it.
D3D9_COPY_STOCK = '''                    try_copy(g_proton.arch_pe_dir("wine/" + d7vk_path, True) + "d3d9.dll", "drive_c/windows/syswow64",
                            prefix=self.prefix_dir, track_file=tracked_files, link_debug=True, optional=optional)
'''


def patch(path: Path) -> None:
    source = path.read_text()
    if MARKER in source:
        ast.parse(source)
        return
    if DDRAW_COPY not in source:
        raise RuntimeError("could not find Proton's D7VK DirectDraw copy block")
    addition = f"                    {MARKER}\n{D3D9_COPY}"
    for existing in (D3D9_COPY_STOCK, D3D9_COPY):
        if existing in source:
            source = source.replace(existing, addition, 1)
            break
    else:
        source = source.replace(DDRAW_COPY, DDRAW_COPY + addition, 1)
    ast.parse(source)
    temporary = path.with_name(path.name + ".winsteam-new")
    temporary.write_text(source)
    os.chmod(temporary, path.stat().st_mode)
    os.replace(temporary, path)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(f"usage: {sys.argv[0]} PROTON")
    patch(Path(sys.argv[1]))
