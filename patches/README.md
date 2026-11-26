# Compatibility patches

`reapply-wineland-patches.sh` discovers `[0-9][0-9]-*.sh` here in filename
order. Each module receives a mode followed by the installed Proton
directory, owns its payload under `data/`, and must be safe to run repeatedly.

| Module | What it does | Required |
|---|---|---|
| `10-proton-native-steam.sh` | Completes `PROTON_NATIVE_STEAM` in the `proton` script for the launch path WinSteam uses | yes |
| `30-wine-cross-gpu-cef.sh` | Lets the Steam client's own UI be drawn from a GPU that is not driving the display, on builds that cannot do that themselves | no |
| `40-d7vk-steam-overlay.sh` | Gives D7VK a Vulkan loader order the Steam overlay can use | yes |

There is no module 20; see [Module 20 (retired)](#module-20-retired).

The build WinSteam targets is named in `supported-tag`
(`wineland-11.0-20261124`). The base is
[proton-salkim](https://github.com/nanomatters/proton-salkim), the fork
formerly published as Wineland / `nanomatters/proton-cachyos`; its Wine tree
is `nanomatters/wine-salkim`, formerly `wine-wineland`.

## Running the modules

    reapply-wineland-patches.sh [TOOL_DIR]                      apply
    reapply-wineland-patches.sh --check [TOOL_DIR]              verify everything
    reapply-wineland-patches.sh --check --tool-only [TOOL_DIR]  verify the build alone

`TOOL_DIR` defaults to the configured build. `winsteam-update.sh update` runs
the apply form on every build it installs, because the modules change files
inside the tool tree and a new tree has none of their work.

`--tool-only` verifies the Proton build and nothing outside it. Module 40's
`check` also compares the prefix's `syswow64/d3d9.dll` with the build's DXVK,
and right after an upgrade the prefix still holds the previous build's files:
Proton refreshes them at the next client start, not before. The launch gate
in `run-winsteam-safe.sh` used to ask the full question, so it refused the
one launch that would have repaired the state it was refusing over, and every
upgrade was a dead end. The gate and `winsteam-setup.sh`'s verify step now
ask `--check --tool-only`. The full `--check` is still the right question
once the client has started on the new build.

## Module 10: the native-Steam proton patch

proton-salkim supports `PROTON_NATIVE_STEAM=1` itself, in stable releases
since `wineland-11.0-20261119` and `20261124`: its `proton` script drops the
builtin `steam.exe` DLL override, sets `PROTON_DISABLE_LSTEAMCLIENT=1` and
turns its Wayland overlay bridge off so the Windows client draws its own
overlay. That is not enough for the way WinSteam starts the client, which is
through the Steam Linux Runtime entry point rather than UMU. On that path the
stock script still does four things, and `data/wineland-local-proton.patch`
guards each behind the same variable:

1. Prefix setup copies `SteamService.exe` over the client's `steam.exe`,
   and Proton's own `steamclient` and overlay DLLs beside it, on every start.
   The real bootstrap is replaced by a binary that prints its usage and
   exits.
2. `run()` prefixes the command with the `steam-runtime-launcher-interface-0`
   adverb, which registers the process with a running Steam client. The
   process being launched is a Steam client.
3. The launch goes through the builtin `system32\steam.exe` stub, which
   forwards to the Linux client and exits. The patch runs `wine` on the real
   `steam.exe` directly.
4. Under Wayland, with its overlay bridge off, the script sets
   `DISABLE_VK_LAYER_VALVE_steam_overlay_1=1` to switch the *Linux* client's
   overlay off as well. The Windows client ships its own Vulkan overlay layer
   (`SteamOverlayVulkanLayer.dll`), and that layer's manifest names the same
   variable as its `disable_environment`. Every game the Windows client
   starts inherits the session environment, so the assignment turned the
   overlay off in native-Vulkan and D7VK titles: measured on
   `wineland-11.0-20261124` with The Longest Journey, where the layer was
   absent from the game's module list and the overlay never drew, and present
   and drawing once the assignment was skipped. This hunk is new in 0.2.0.

Upstream's own `PROTON_NATIVE_STEAM` block is left untouched. The patch is
generated against the `wineland-11.0-20261124` script and applies to it
without fuzz. `apply` keeps the stock script as `proton.orig`, checks that the
result still parses as Python, and restores the original if anything fails.

"Patched" means the marker hunk 3 leaves in the script,
`bypassing (the )?builtin steam\.exe stub`. The tool auto-detection in
`winsteam-env.sh` and `winsteam/env.py` and `winsteam_compat.py works` use
that expression. The string `PROTON_NATIVE_STEAM` is not a test for anything:
every stock proton-salkim and proton-cachyos build now contains it.

The module's own `check` asks more than that, because the marker only says
that *some* version of the patch is in. A build patched by an earlier WinSteam
carries the marker and lacks whatever hunks were added since, and starts fine
while misbehaving quietly. So `check` passes only when the whole current
patch un-applies cleanly (`patch -f -R --dry-run`; `-f` because `--batch`
decides an unapplied patch "looks unreversed", ignores `-R` and reports
success on a stock script). A script that carries the marker but not the
whole patch is reported as an older version, and `apply` replaces it: back to
`proton.orig`, then the current patch. Without a `proton.orig` it refuses
rather than guess.

## The Steam Linux Runtime is not a patch, but it is WinSteam's now

Proton is started through the Steam Linux Runtime's `_v2-entry-point`. The
only copy used to be the one in the Steam library
(`steamapps/common/SteamLinuxRuntime_4`), and that library is shared with the
Windows client WinSteam runs. The Windows client treats every app in it as
its own. The runtime has no Windows depots, so when Valve publishes a runtime
update and the Windows client is the first to notice, it "updates" the app to
nothing:

    AppID 4183110 starting commit ... to "D:\Steam\steamapps\common\
    SteamLinuxRuntime_4" : 0 updated, 0 moved, 8003 deleted files

That is from 2026-11-26, during the first session on the new build; the same
thing happened on 2026-08-21. `_v2-entry-point` is among the deleted files,
so the session that did it was the last one that could start.

`winsteam-runtime.sh` gives WinSteam its own copy, in
`<Steam>/winsteam-runtime/SteamLinuxRuntime_4`: outside `steamapps/`, where
neither client's content system looks, and inside the Steam directory because
that is the one place certain to be visible from Steam's Flatpak sandbox.
`ensure` copies the library's runtime when that one is intact and otherwise
downloads Valve's published build of the same runtime from
`repo.steampowered.com/steamrt4/images/` and checks it against the
`SHA256SUMS` beside it. `run-winsteam-safe.sh` runs `ensure` before every
client start (a no-op once the copy exists), `winsteam-update.sh update` and
setup run it too, and `update` replaces the copy with Valve's current build.
"Intact" is measured, not assumed: the entry point, the launcher it execs and
a platform image with its file manifest. An emptied runtime directory still
exists and still has subdirectories.

This protects WinSteam. It does not stop the Windows client doing the same to
the other Linux-only tools in the library (Proton builds, the other
runtimes); the Linux client restores those when it next validates them. See
the README's known issues.

## Module 30: the cross-GPU CEF payload (optional)

The payload is the Wine side of
[`nanomatters/wine-salkim#2`](https://github.com/nanomatters/wine-salkim/pull/2)
(filed as `wine-wineland#2`, closed upstream without being merged) at commits
`043c70099bc` and `f231fff7fdc`: a `win32u.so` and a `winewayland.so` that
replace the release's own. With them the Steam client's UI (CEF,
`steamwebhelper`) can render on a GPU other than the one driving the display,
on a build whose own Wine cannot present it from there. Without them WinSteam
still runs; on such a build the client UI renders in software and nothing
else changes. That is why the module skips a build the payload does not fit
instead of refusing it.

`wineland-11.0-20261124` draws the interface from another GPU without the
payload, and the module reports `not needed` for it. "Not needed" is about
drawing. What that costs the desktop, and why WinSteam still renders the
interface in software when its GPU is not one the desktop is shown on, is
under
[The compositor load and the display-GPU rule](#the-compositor-load-and-the-display-gpu-rule).
The payload is not obsolete: it presents in a different way from that build
(see [Builds that draw without the payload](#builds-that-draw-without-the-payload)),
and it is the one known candidate for making cross-GPU acceleration usable.

The libraries were built for `cachyos-wineland-11.0-20260713.1-slr`, recorded
in `data/wine-cross-gpu-cef/built-against`. That file is not `supported-tag`.
`supported-tag` names the build WinSteam as a whole targets, which stopped
being the build the payload was made for when the payload became optional;
`built-against` is used in diagnostics only. The generic x86-64 build of the
payload is also valid in the x86-64-v3 and wow64 release layouts.

### Which builds get the payload

Which releases the payload may be applied to is measured, not assumed. Wine's
internal ABIs are not stable between builds, but they also do not move on
every build, and comparing release tags rejected every sibling of the one the
payload was built on. `winsteam_compat.py` fingerprints the four crossings
the payload makes into the tree around it (`win32u.dll`'s syscall table,
`win32u.so`'s exports, the `win32u` symbols the untouched unix drivers
import, and `ntdll.so`'s exports), and the module installs the payload only
into a build whose fingerprint is listed in `compat-fingerprint`.

The `11.0-20260713` releases through `.2rc` (including `.beta10`) all measure
the same. The older `11.0-20260703` build and the newer `11.0-20260713.2` do
not. `.2` changed the layout of `struct client_surface` itself (a field
inserted mid-struct in `include/wine/gdi_driver.h`), which no symbol table
shows, so it needs a payload rebuilt from the PR branch rebased onto its Wine
tree, not a fingerprint waiver. `wineland-11.0-20261124` does not match
either: it measures `6b34013a1dde4df8`, with `ntdll_exports`, `pe_syscalls`
and `win32u_exports` all different from the recorded build. It gets no
payload, and to draw the interface it needs none (below). The payload was not
rebuilt for it.

That is a fingerprint, not a proof: struct *layouts* crossing those interfaces
appear in no symbol table. It is therefore an equality test against a recorded
measurement rather than a compatibility heuristic. A build earns the payload
by matching what was tested, not by looking close enough.

The PR names one new status and flag in the existing server wire structures;
it adds no request or structure field. The protocol-version handshake lives in
`ntdll.so` and `wineserver`, so those two files intentionally remain the
matching originals from the installed release while the patched driver pair
continues to use the unchanged wire layout.

### Builds that draw without the payload

Upstream wine-salkim `915c504286` ("winewayland.drv: Identify the compositor
GPU", 2026-09-01) makes Wine look up which GPU the compositor runs on. A
build that has it was measured to draw the client UI from another GPU with
nothing replaced: `wineland-11.0-20261124` on 2026-11-26, with the interface
on an RTX 5090 and the monitors on an RX 9060 XT. The client reported
hardware compositing and every page was drawn correctly.

The module recognises such a build by a string that commit added to
`winewayland.so`, `compositor main device PCI identity unavailable`.
`winsteam_compat.py native TOOL_DIR` answers the same question (exit 0 or 1)
from the same bytes, `NATIVE_CROSS_GPU_MARKER`, and a test keeps the two
spellings equal. The string marks the Wine generation that was measured;
that the commit is the cause was not isolated. It is read from the installed
`winewayland.so`, so with the payload swapped in the answer is no, and the
payload being installed answers instead.

The build and the payload do it differently. Upstream's change identifies
the compositor GPU, and the compositor still receives the render GPU's
buffers. The payload, when the render GPU is not the compositor's, hands the
compositor shared-memory buffers instead, and keeps dma-buf presentation
when both are the same GPU. That is read from the payload's source. The
compositor was never sampled with the payload installed, on any build.

So `not needed` says that the build draws without the payload, and nothing
about what drawing that way costs. Whether the payload avoids the load
described under
[The compositor load and the display-GPU rule](#the-compositor-load-and-the-display-gpu-rule)
is not measured.

### Modes

| Mode | The payload fits the build | It does not fit; the build draws across GPUs itself | It does not fit; the build does not |
|---|---|---|---|
| `apply` | installs the payload, keeping the originals as `*.winsteam-orig` | prints the `not needed` line, exits 0 | prints the `skipped` line, exits 0 |
| `check` | the payload must be installed, else exit 1 | nothing to verify, prints the same `not needed` line, exits 0 | nothing to verify, prints the same `skipped` line, exits 0 |

The two lines:

    not needed: <tag> identifies the compositor GPU itself; the Steam UI can use GPU acceleration without the cross-GPU CEF payload
    skipped: cross-GPU CEF payload does not fit <tag>; Steam UI will use software CEF

The `skipped` line is followed by one naming the build the payload was built
against and what the fingerprint check found.

`check` therefore answers "is this build in the state the module would leave
it in", and exits 0 for a build that correctly has no payload. Two other
questions have their own modes, and neither prints anything:

    30-wine-cross-gpu-cef.sh active TOOL_DIR
    30-wine-cross-gpu-cef.sh usable TOOL_DIR

`active` exits 0 only when both payload libraries are installed in that
build. `usable` exits 0 when the payload is installed or the build draws
across GPUs itself: "can GPU acceleration take effect in this build".
`usable` is asked on every client start, so both modes compare two files,
`usable` also searches one library, and neither measures the build.

Two things did not change when the module became optional. The payload is
never installed into a build it was not measured to fit, and the payload
found sitting in a build it does not fit is an error in both `apply` and
`check`. A build that cannot be measured at all (unreadable tree, missing
`winsteam_compat.py`) is also an error, not a skip.

### What reads `usable`

`winsteam-cef.sh` resolves the client UI's rendering mode.
`WINSTEAM_CEF_MODE` is `software` by default (`-cef-disable-gpu`). A
configured `gpu` resolves to software as well in four cases, each with its
reason in the `cef:` line of the launch log:

1. The build can present across GPUs neither by itself nor with the payload
   (`usable` fails).
2. The client starts in Big Picture (`UIMODE=bigpicture`, or `-gamepadui`,
   `-bigpicture` or `-tenfoot` among the client arguments).
3. The selected GPU is known not to be one the desktop is shown on
   (`winsteam_gpu.py drives-display SELECTOR` exits 1). WinSteam asks the
   compositor for its outputs (KDE, Hyprland and Sway are supported), or sees
   that only one card has a display attached. Where it cannot tell (exit 3),
   acceleration is kept.
4. Steam is a Flatpak and its overrides pin rendering to another GPU than
   the selected one (`winsteam_gpu.py pinned-elsewhere SELECTOR` exits 0).
   The sandbox has the last word on the GPU variables, so the selection then
   says nothing about where the interface is drawn.

The resolver checks them in that order. The saved preference is never
rewritten, and it takes effect wherever none of the four applies. A machine
with one GPU is unaffected.

Run the resolver directly to see the decision; it starts nothing. On a
machine with the interface GPU and the monitors on different cards:

    $ sh winsteam-cef.sh
    mode:     gpu
    args:     <none>
    gpu:      0000:01:00.0
    decision: software (GPU acceleration is configured on 0000:01:00.0, but the desktop is shown on another GPU: accelerating the interface from a GPU the desktop is not shown on overloads the desktop compositor)
    flag:     -cef-disable-gpu
    env:      <none>

`WINSTEAM_CLIENT_ARGS=-gamepadui sh winsteam-cef.sh` shows the Big Picture
case.

The same rules are applied in three other places, so they cannot disagree
with the resolver. `winsteam-game.sh` and the launcher stop tying a game's
GPU to the interface GPU when acceleration is not in effect. Settings shows
the checkbox and the GPU picker as usable on a build where `usable` holds;
while acceleration is ticked and the selected GPU falls under case 3 or 4, a
note beside the picker says it is not used and why, and the description says
Big Picture always uses CPU rendering. On a build where `usable` fails,
Settings shows the row as unavailable with the reason, and a save leaves
`WINSTEAM_CEF_MODE` and `WINSTEAM_CEF_GPU` on disk as they were, so the
preference applies again on a build that can use it.

`WINSTEAM_CEF_FORCE_GPU=1` switches all four cases off and passes the GPU
selection through. It is for measuring, and on a two-GPU machine it
reproduces the load described below. It is an environment override, not a
setting, and nothing saves it.

### The compositor load and the display-GPU rule

Cases 2, 3 and 4 exist because drawing correctly turned out to be half of
it. With the interface on one GPU and the monitors on the other, the desktop
compositor (`kwin_wayland`) took most of the machine for as long as the
Steam window was up. Measured 2026-11-26 on `wineland-11.0-20261124`, the
interface on an RTX 5090 and both monitors on an RX 9060 XT, KDE Plasma on
Wayland, Steam as a Flatpak. Client only, no game, sampled once a second on
a 32-core machine; CPU is in percent of one core:

| Client start | `kwin_wayland` CPU | System CPU |
|---|---|---|
| Big Picture, GPU acceleration, 30 s | 2888 % median | 93 % |
| Big Picture, software, 30 s | 3 % median | 6 % |
| Desktop mode, GPU acceleration | about 2600 % from one second after the first frame, for the four seconds until a watchdog stopped the client | 91 to 95 % |
| Desktop mode, `gpu` configured, with the four cases in place | 19 % median, 30 % at most | 4 % |

The whole desktop stutters while it lasts, and it ends the second the client
stops. Games presenting across the same two GPUs do not cause it.

Not known: why the compositor does this (the kernel, KWin and CEF log
nothing, and nothing sampled KWin's threads); whether it happens with the
interface on the display GPU of a two-GPU machine, which is why the Big
Picture case has no exception; whether it happens on other two-GPU machines.
Not covered: switching to Big Picture from inside a client that was started
in desktop mode with acceleration in effect.

The payload is the one known candidate for a fix, for the reason under
[Builds that draw without the payload](#builds-that-draw-without-the-payload).
Measuring it needs a payload rebuilt for the release's Wine tree. If a
rebuilt payload measures clean, case 3 becomes "unless the payload is
installed" (`active`).

## The whitelist

`compat-index.json` is the measurement taken ahead of time, and it is the
*whitelist*: the wizard, the settings dialog and `winsteam-update.sh` offer
only the builds it records as supported, so an unmeasured release is never
presented as installable. It records two separate verdicts per build.

| Field | Question | Decided by |
|---|---|---|
| `status` | Does WinSteam work on this build? `supported` or `incompatible`, with a `reason` | `winsteam_compat.py works TOOL_DIR`: module 10 is applied or applies, and the build's D7VK is the commit the module 40 payload was built from |
| `cef_gpu` | Can GPU acceleration of the Steam interface take effect in this build? `true` or `false` | the optional CEF payload fits (the fingerprint above, `winsteam_compat.py check TOOL_DIR`), or the build draws across GPUs without it (`winsteam_compat.py native TOOL_DIR`) |

`status: supported` is what puts a build on the whitelist. `cef_gpu: false`
does not keep it off. `wineland-11.0-20261124` is `supported` with
`cef_gpu: true`: the payload does not fit it and it draws without one.
`cef_gpu` is about the build. Whether acceleration is used on a given machine
is decided at each start (see [What reads `usable`](#what-reads-usable)). The
three indexed `cachyos-wineland-11.0-20260713` builds
are `incompatible` in this release although the CEF payload fits two of them:
their D7VK is v2.0 (`d849777d4a`) and the module 40 payload is now built from
v2.3.

New releases are measured case by case with the `whitelist-wineland` procedure,
skill (`winsteam_compat.py index-add INDEX TAG TOOL_DIR` writes the entry and
prints the verdict, with the payload as "fits", "is not needed" or "does not
fit").
The index is a hint and nothing more: the patch modules ignore it and
measure whatever tree they were actually pointed at.
`WINSTEAM_IGNORE_COMPAT_INDEX=1` lets `winsteam-update.sh` download a build
the index does not whitelist, and the modules then decide.

## The D7VK Steam overlay seam (module 40)

The overlay for DirectDraw and Direct3D 3-7 titles composites in D7VK's
Vulkan present path. `winsteam_renderer.py` stages the real Khronos loader as
`vulkan-1.dll` beside the game executable, and that loader reads the prefix's
implicit-layer registry and inserts Valve's own `VK_LAYER_VALVE_steam_overlay`
-- the same mechanism the native-Vulkan renderer already uses. Stock D7VK
would probe `winevulkan.dll` before `vulkan-1.dll`, so module 40 installs a
stock-source D7VK `ddraw.dll` rebuilt with only that order swapped
(`source/d7vk-vulkan-loader-order.patch`), plus debug-level present-site
counters (`source/d7vk-present-log.patch`). The loader must never be staged
as `winevulkan.dll` to meet stock D7VK halfway: wined3d loads that name in
the same process (`dlls/wined3d/adapter_vk.c`) and deadlocks inside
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
loudly -- a hazard measured pairing by pairing, not assumed
(`D7VK-ABI-CONTRACT.md` is the record). Module 40 still removes that fork
wherever an older WinSteam left it.

The ABI rule in one line: **a file named `d3d9.dll` in the prefix must be
byte-identical to the DXVK build Proton installs, verified by hash, never by
"it launched".**

### The current payload: D7VK v2.3, built standalone

`data/d7vk-steam-overlay/provenance` is the authority for the payload's
identity; the values are not repeated here. In summary, the shipped
`ddraw.dll` is built from D7VK v2.3, the D7VK that
`wineland-11.0-20261124` ships, with the two patches above. It was built
standalone with D7VK's own release recipe (meson and the system mingw-w64
GCC, 32-bit target), not inside a Proton tree or the Proton SDK container,
and a second from-scratch build produced the same bytes. Against the stock
`ddraw.dll` of that Proton build its imports differ in the C runtime only
(UCRT rather than `msvcrt.dll`); the other imported DLLs and the export table
are the same, and neither file imports `d3d9.dll`. The file also records the exact
configure line, toolchain versions and `SOURCE_DATE_EPOCH`, and the identity
of the v2.0 payload it replaced.

### What a Proton update does to module 40

The payload only fits the D7VK it was built from, and the module enforces
that instead of assuming it. `provenance` records the D7VK commit and the
payload's sha256; both `apply` and `check` compare that commit against the
build's own `files/lib/wine/d7vk/version`. When a release ships a different
D7VK the user sees, in both modes:

    ERROR: this build's D7VK is not the one the payload was built from
           build   : D7VK <the release's commit> (<its tag>)
           payload : D7VK <the recorded commit> (<its describe>)
           a stale ddraw.dll over a newer D3D9 backend fails silently;
           rebuild the payload (see data/d7vk-steam-overlay/provenance)

Refusing is the point: the old module would reinstall its stale `ddraw.dll`
over the newer D7VK and then report OK, because it compared only against its
own hash. The gate also fires on a matching hash, so a tool that a pre-gate
apply already overwrote is caught after the fact. Unlike module 30, this
module has no skip: a build with another D7VK is `incompatible` in the index
and is not offered.

Rebuilding the payload for a new D7VK is a data change only -- rebuild per
the recipe in `provenance`, update its `PAYLOAD_SHA256`/commit fields, and
replace `ddraw.dll`; the script is not edited. The loader-order patch applied
to v2.3 unchanged and the present-log patch had to be re-diffed. D7VK v2.4
rewrote the lines around the loader probe (`cbd2206d72`), so expect to
re-diff the loader-order patch for v2.4 or later. A release that merely re-tags the
same D7VK commit passes the gate and applies normally, which is the other
half of the requirement (observed with the v2.0 payload: `.3rc` described
the then-pinned commit as `v3.0.2-31-g...` instead of `v2.0`).

Module 40 deliberately does not use `winsteam_compat.py`'s fingerprint: that
measures the unix-side ELF crossings the CEF payload makes (`win32u.so`,
`ntdll.so`, syscall numbering), and this payload is a PE DLL whose
compatibility axes -- the D7VK source commit and the DXVK `d3d9.dll` pairing
-- are invisible to it. The D7VK commit is instead read directly by
`winsteam_compat.py works`, which is what sets a build's `status`.

`check` also verifies the prefix when one exists: `syswow64/d3d9.dll` must
hash-match the tool's own DXVK build (the ABI rule above, now asserted rather
than stated), and a `syswow64/ddraw.dll` that is not the loader-order build
gets a note naming `ddraw.dll` -- because the message D7VK itself prints in
that state, "d3d9.dll might not be DXVK!", points at the wrong file. Stock
proton still has that trap (its `d7vkddraw` copy passes `optional=optional`,
so a half-installed prefix is non-fatal there); the prefix check is where it
becomes loud. A machine with no prefix yet gets a note and a pass, and
`--tool-only` skips the prefix comparison altogether (see
[Running the modules](#running-the-modules)).

One residue is documented rather than closed: a `.winsteam-overlay-orig`
backup hand-copied into a build whose installed `ddraw.dll` is already the
payload cannot be told from a real backup. Apply now refreshes the backup
whenever the installed file is stock and differs from it, which closes every
path where the stock bytes are still on disk.

## Module 20 (retired)

WinSteam 0.1 had a module 20 that rewrote one function prologue in the
shipped DXVK `dxgi.dll`, because Valve's overlay hot-patcher could not decode
the instruction the compiler had emitted there, and the overlay never drew in
games that create their swap chain through
`IDXGIFactory2::CreateSwapChainForHwnd`. DXVK fixed that at the source: its DXGI entry points have been
built hot-patchable since 3.1
([doitsujin/dxvk#5832](https://github.com/doitsujin/dxvk/pull/5832), reworked
to `ms_hook_prologue` in
[#5846](https://github.com/doitsujin/dxvk/pull/5846)), and every build
WinSteam offers ships DXVK 3.1 or later. The module, its helper, its source
patch and their tests were deleted in 0.2.0.

## `source/`

`source/` keeps the source form of the patches whose runtime form ships in
`data/`: the two D7VK patches the module 40 payload is built with, and the
upstream submission of the native-Steam proton change. Setup applies the
runtime forms because the compatibility tool is installed as a prebuilt
release rather than built from source on the user's machine. `source/` is
not installed by the package.

## Steam Input and the controller puck

Steam Input for a Steam Controller on its puck (`28de:1304`) depends on one
setting: the puck has to be listed as a raw HID device, `WINSTEAM_HIDRAW`
containing `0x28DE/0x1304` (Settings, "Controllers (raw HID)"). The setting
is empty by default. `run-winsteam-safe.sh` exports it as
`PROTON_ENABLE_HIDRAW`.

Measured 2026-11-26 on `wineland-11.0-20261124` with Sekiro (814380), the
controller out of its dock and switched on, and the host's `hid-steam` bound
to every puck interface:

| | setting empty | `0x28DE/0x1304` |
|---|---|---|
| HID devices the client opens | 1: the vendor interface `MI_06` | 5: `MI_02`..`MI_05` (collection `COL03` of each) and `MI_06` |
| `logs/controller.txt` | `Docked slot = true`, controller 0 `disconnected`; no change when the controller is switched on | controller 0 `wireless_established`, `Steam Controller reserving XInput slot 0` |
| `config/virtualgamepadinfo.txt` | 0 bytes | slot 0: `Steam Controller`, `0x28de`/`0x1302`, `type=steam` |
| Per-game layout | not applied to any controller | loaded for controller 0 when the game takes focus, the desktop layout when it loses it |
| In the game | sticks and buttons work | sticks, buttons and the right trackpad work; the Steam button opens the overlay |

With the setting empty the game still gets a gamepad, which is why a game
answering the controller is not evidence of Steam Input. winebus registers
the controller on its own as `WINEBUS\VID_28DE&PID_1304`, "Wine XInput
compatible device", in the second it is switched on, and the game reads it
through XInput. The client never learns of it: no layout, no Steam button,
no gyro. The firmware can also act as a mouse and keyboard without any
driver ("lizard mode": every slot interface carries Mouse and Keyboard
top-level usages), which is how The Longest Journey (6310) followed the pads
on 2026-08-23 while the client logged the controller as disconnected. The
check that Steam Input is live is the client's own log and
`virtualgamepadinfo.txt`, as in the table.

The slot interfaces are hidden without the setting because winebus does not
hand a hidraw mouse or keyboard to Windows as raw HID unless told to
("Ignoring unsupported %04X:%04X hidraw mouse/keyboard" in
`dlls/winebus.sys/main.c`; the string is in this build's `winebus.sys`). With
the setting each slot interface reaches Windows as three HID collections, and
the client opens the vendor one.

Nothing has to change on the host. `winedevice.exe` opens all five puck
hidraw nodes with or without the setting, and `hid-steam` gives the
controller up while they are open. In the run with the setting on, the
controller was on when the session started: two seconds later `hid-steam`
logged `Steam Controller '<serial>' disconnected` and removed its `Wireless
Steam Controller` and `Steam Controller Motion Sensors` input nodes, and it
logged `connected` and registered them again three seconds after the session
ended. In the run with the setting empty the controller was switched on
during the session, and it got no kernel input node at all.

Scope the setting to the controller. `1` makes every HID device raw HID, and
a game that enumerates HID at startup then walks all of them.

Not measured: gyro (it was not reported working, and the layout in use may
not map it); a legacy DirectDraw title with the setting on, so the August
conclusion that per-game Steam Input cannot be reached for those titles is
neither confirmed nor refuted, only shown to have been taken with the setting
empty; the controller wired over USB (`28de:1302`) or over Bluetooth; whether
Wine's own XInput device and Steam's virtual gamepad both reach a game when
the setting is on. With the setting on the client also lists `MI_06` as a
second controller ("Controller 4") that connects and disconnects about 20 s
later, and logs `BYieldingCompleteSteamControllerRegistration ... Invalid
Parameter`; neither affected input.
