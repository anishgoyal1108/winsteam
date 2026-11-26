# Compatibility patches

`reapply-wineland-patches.sh` discovers `[0-9][0-9]-*.sh` here in filename
order. Each module receives `apply` or `check` followed by the installed Proton
directory, owns its payload under `data/`, and must be safe to run repeatedly.

The Wine payload implements
[`nanomatters/wine-wineland#2`](https://github.com/nanomatters/wine-wineland/pull/2)
at commits `043c70099bc` and `f231fff7fdc`. The libraries were built from that
branch for `cachyos-wineland-11.0-20260713.1-slr`, recorded in `supported-tag`.
The generic x86-64 build is also valid in the x86-64-v3 and wow64 release
layouts.

Which *other* releases it may be applied to is measured, not assumed. Wine's
internal ABIs are not stable between builds, but they also do not move on every
build, and comparing release tags rejected every sibling of the one the payload
was built on -- which made first-time setup fail on any other release with
nothing the user could do about it. `winsteam_compat.py` fingerprints the four
crossings the payload makes into the tree around it (`win32u.dll`'s syscall
table, `win32u.so`'s exports, the `win32u` symbols the untouched unix drivers
import, and `ntdll.so`'s exports) and the module applies the payload only to a
build whose fingerprint is listed in `compat-fingerprint`. The
`11.0-20260713` releases through `.2rc` (including `.beta10`) all measure the
same; the older `11.0-20260703` build and the newer `11.0-20260713.2` do not.
`.2` changed the layout of `struct client_surface` itself (a field inserted
mid-struct in `include/wine/gdi_driver.h`), which no symbol table shows, so it
needs a payload rebuilt from the PR branch rebased onto its Wine tree -- not a
fingerprint waiver.

That is a fingerprint, not a proof: struct *layouts* crossing those interfaces
appear in no symbol table. It is therefore an equality test against a recorded
measurement rather than a compatibility heuristic -- a build earns the payload
by matching what was tested, not by looking close enough.

`compat-index.json` is the same measurement taken ahead of time, and it is
the *whitelist*: the wizard, the settings dialog and `winsteam-update.sh`
offer only the builds it records as supported, so an unmeasured release is
never presented as installable. New releases are measured case by case with
the `whitelist-wineland` procedure, which replaced the old CI watcher --
upstream will not take the payload's PR, so each release is triaged by
hand. The index is still a hint and nothing more: the patch module ignores
it and fingerprints whatever tree it was actually pointed at.

The PR names one new status and flag in the existing server wire structures;
it adds no request or structure field. The protocol-version handshake lives in
`ntdll.so` and `wineserver`, so those two files intentionally remain the
matching originals from the installed release while the patched driver pair
continues to use the unchanged wire layout.

## The D7VK Steam overlay seam (module 40)

The overlay for DirectDraw and Direct3D 3-7 titles composites in D7VK's
Vulkan present path. `winsteam_renderer.py` stages the real Khronos loader as
`vulkan-1.dll` beside the game executable, and that loader reads the prefix's
implicit-layer registry and inserts Valve's own `VK_LAYER_VALVE_steam_overlay`
-- the same mechanism the native-Vulkan renderer already uses. Stock D7VK
would probe `winevulkan.dll` before `vulkan-1.dll`, so module 40 installs a
stock-source D7VK `ddraw.dll` rebuilt with only that order swapped
(`source/d7vk-vulkan-loader-order.patch`). The loader must never be staged as
`winevulkan.dll` to meet stock D7VK halfway: wined3d loads that name in the
same process (`dlls/wined3d/adapter_vk.c`) and deadlocks inside
`DirectDrawCreate` when it finds a foreign loader -- measured on 6310, which
froze before showing a window until the shadow was withdrawn. Nothing
D3D9-shaped is hooked and no prefix DLL changes meaning.

This is deliberately not the old seam. The previous module 40 shipped a
forked D7VK `ddraw.dll` with its D3D9 backend split into a separate
`d3d9.dll`, and patched `proton` to install that backend as the prefix's
`syswow64/d3d9.dll` -- giving Steam a `Direct3DCreate9` import to hook at the
price of changing what `d3d9.dll` means for every other title in the shared
prefix. The D7VK and DXVK builds' private COM bridges share GUIDs but not
vtable shapes, so a mismatched pair corrupts silently instead of failing
loudly -- a hazard measured pairing by pairing, not assumed. Module 40 now
does the opposite of installing a payload: it removes that fork wherever an
older WinSteam left it and verifies the tool is otherwise stock.

The ABI rule in one line: **a file named `d3d9.dll` in the prefix must be
byte-identical to the DXVK build Proton installs, verified by hash, never by
"it launched".**

`source/` keeps the corresponding upstream source submissions for the older
Proton and DXVK work. Setup applies their runtime forms from `data/` because
the compatibility tool is installed as a prebuilt release rather than built
from source on the user's machine.
