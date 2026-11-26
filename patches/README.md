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

### What a Proton update does to module 40

The payload only fits the D7VK it was built from, and the module now enforces
that instead of assuming it. `data/d7vk-steam-overlay/provenance` records the
D7VK commit and the payload's sha256; both `apply` and `check` compare that
commit against the build's own `files/lib/wine/d7vk/version`. When a release
ships a different D7VK the user sees, in both modes:

    ERROR: this build's D7VK is not the one the payload was built from
           build   : D7VK <the release's commit> (<its tag>)
           payload : D7VK <the recorded commit> (<its describe>)
           a stale ddraw.dll over a newer D3D9 backend fails silently;
           rebuild the payload (see data/d7vk-steam-overlay/provenance)

Refusing is the point: the old module would reinstall its stale `ddraw.dll`
over the newer D7VK and then report OK, because it compared only against its
own hash. The gate also fires on a matching hash, so a tool that a pre-gate
apply already overwrote is caught after the fact. Rebuilding the payload for a
new D7VK is a data change only -- rebuild per the recipe in `provenance`,
update its `PAYLOAD_SHA256`/commit fields, and replace `ddraw.dll`; the script
is not edited. A release that merely re-tags the same D7VK commit (observed:
`.3rc` describes the pinned commit as `v3.0.2-31-g...` instead of `v2.0`)
passes the gate and applies normally, which is the other half of the
requirement.

Module 40 deliberately does not use `winsteam_compat.py`'s fingerprint: that
measures the unix-side ELF crossings the CEF payload makes (`win32u.so`,
`ntdll.so`, syscall numbering), and this payload is a PE DLL whose
compatibility axes -- the D7VK source commit and the DXVK `d3d9.dll` pairing
-- are invisible to it. Extending the schema would have forced a re-record of
every whitelisted build for an axis the CEF payload does not have.

`check` also verifies the prefix when one exists: `syswow64/d3d9.dll` must
hash-match the tool's own DXVK build (the ABI rule above, now asserted rather
than stated), and a `syswow64/ddraw.dll` that is not the loader-order build
gets a note naming `ddraw.dll` -- because the message D7VK itself prints in
that state, "d3d9.dll might not be DXVK!", points at the wrong file. Stock
proton still has that trap (its `d7vkddraw` copy passes `optional=optional`,
so a half-installed prefix is non-fatal there); the prefix check is where it
becomes loud. A machine with no prefix yet gets a note and a pass.

One residue is documented rather than closed: a `.winsteam-overlay-orig`
backup hand-copied into a build whose installed `ddraw.dll` is already the
payload cannot be told from a real backup. Apply now refreshes the backup
whenever the installed file is stock and differs from it, which closes every
path where the stock bytes are still on disk.

## Steam Input and the controller puck

A legacy game moving under the Steam Controller is not evidence of Steam
Input, the overlay, or anything in this repository. The puck's four slot
interfaces are, at the USB descriptor level, plain HID Mouse+Keyboard pairs
("lizard mode"); the kernel binds them to `hid-generic` (`hid-steam` is not
loaded), so the firmware's mouse and keyboard reports reach the compositor
and then wine like any other pointer -- with no Steam process running at all.
Measured 2026-08-23 on The Longest Journey (6310): no controller config for
the title exists on either client, and during real sessions the in-prefix
client logged the controller as disconnected while the game still followed
the pads. A point-and-click answering a gamepad is expected firmware
behaviour, not a finding.

Per-game Steam Input for legacy titles under WinSteam is not reachable. The
in-prefix client does identify the real AppID (`Opted-in Controller Mask for
AppId 6310`, `RunningAppID`) and runs a live Steam Input stack, but winebus
surfaces only the puck's vendor interface MI_06 to Windows -- it refuses
hidraw mice and keyboards, which is what every slot interface is -- so the
client can talk to the puck and never read controller reports from it. This
holds with `WINSTEAM_HIDRAW` unset: winebus opens all five puck hidraw nodes
regardless (Valve's VID is Proton-default hidraw), and setting
`PROTON_ENABLE_HIDRAW=0x28DE/0x1304` changes which nodes are surfaced, not
what the slot interfaces are. Two Steam Input stacks only contend when host
Steam also runs, and then on disjoint layers (host: slot hidraw; prefix:
MI_06); neither consumes the evdev stream the game actually receives.

`source/` keeps the corresponding upstream source submissions for the older
Proton and DXVK work. Setup applies their runtime forms from `data/` because
the compatibility tool is installed as a prebuilt release rather than built
from source on the user's machine.
