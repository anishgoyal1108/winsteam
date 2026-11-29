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

No file names a build WinSteam targets. A fresh setup installs the newest
build on the whitelist (`compat-index.json`), and a re-run of setup keeps the
build that is in use. The base is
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

A build is installed only once the modules have gone into it. When one of
them refuses, `update` takes the unpacked tree away again, puts back the copy
of that build it had moved aside (a reinstall keeps it as `<tag>.previous`),
and leaves `WINSTEAM_TOOL` in the config as it was, so the build that worked
before is still the one in use. The downloaded archive stays in the cache.
The same holds for the steps before it: an archive that fails its checksum
or does not unpack changes neither the installed build nor the archive
already in the cache, and with nothing reachable `update` says that instead
of "no asset in release". A checksum that cannot be fetched stops the
install; only one that is not published lets it go on unverified. The
published checksum is fetched first, and an archive in the cache that
matches it is used instead of a download. A build already unpacked under its
tag is patched and recorded as it is (`WINSTEAM_FORCE=1` unpacks it anew).
Every tree `update` installs holds `.winsteam-variant`, the variant it was
built as, and `check` offers a reinstall where this machine needs another.

`--check` asks every module and names each one that fails; applying stops at
the first. `WINSTEAM_PATCH_DIR` names another directory of modules for
`reapply-wineland-patches.sh` alone: it is how the tests put stand-in modules
in place. Module 30 and `winsteam-cef.sh` still read `$WINSTEAM_HOME/patches`.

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

It happened on two occasions. `_v2-entry-point` is among the deleted files,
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

An install is put together beside the copy, under
`SteamLinuxRuntime_4.new.<process id>`, and takes the copy's place only once
it is complete and intact. A failed or interrupted install removes that
directory again and leaves the working copy as it was; one left by a run that
was killed outright is removed by the next install.

This protects WinSteam whatever else happens to the library. The other
Linux-only tools in it (Proton builds, the other runtimes) are kept from the
Windows client another way: before each start WinSteam moves them into a
library folder only the Linux client is told about
(`winsteam/tools_library.py`; the README's known issues). Once the runtime
has been moved there, that is where the private copy is taken from.

## Module 30: the cross-GPU CEF payload (optional)

The payload is a `win32u.so` and a `winewayland.so` that replace the
release's own. With them the Steam client's UI (CEF, `steamwebhelper`) can be
GPU-accelerated on a GPU other than the one the desktop is shown on without
loading the desktop compositor. Without them WinSteam still runs, and keeps
acceleration to a GPU the desktop is shown on. That is why the module skips
a build the payload does not fit instead of refusing it.

### What it changes

Wine shows a window that belongs to another process (the Steam interface is
one: `steamwebhelper` draws into `steam.exe`'s window) by passing each frame
to the window's process as a dma-buf of the GPU that rendered it. A
compositor running on another GPU has to import that buffer, and it cannot
always: an NVIDIA GPU rendering for a desktop on an AMD or Intel GPU is such
a pair. `wineland-11.0-20261124` draws the interface correctly in that
situation, and KWin spends more than twenty CPU cores on it for as long as
the window is up.

With the payload, when the GPU that renders is not the compositor's (the
compositor's device comes from the linux-dmabuf main device, the renderer's
from `VK_EXT_physical_device_drm`), the swapchain images live in a sealed
memfd imported through `VK_EXT_external_memory_host`. The GPU renders
straight into system memory; nothing is copied on the CPU. The compositor is
given that memory in one of two ways:

| Layout | When | How the compositor gets the frame |
|---|---|---|
| `host-dmabuf` | `/dev/udmabuf` can be opened and the compositor takes the format as a linear dma-buf | a udmabuf of the same pages, which its GPU imports without a copy; explicit synchronization as for any dma-buf |
| `host-shm` | otherwise | the memfd as a `wl_shm` buffer, committed once the render fence has signalled |

`/dev/udmabuf` usually belongs to the `kvm` group, so most users get
`host-shm`. KWin takes no RGBA-ordered 8-bit `wl_shm` buffers; for a window
that will go that way the surface offers the BGRA formats only, the client
(DXVK here) lays its pixels out accordingly, and nobody swaps channels on
the CPU. The 10-bit and half-float formats are passed where the compositor
announces them.

Same-GPU presentation and ordinary game windows are untouched: a game's own
top-level window presents through the driver as before. The wineserver
protocol is unchanged, so `ntdll.so` and `wineserver` stay the release's.

`WINE_MANAGED_HOST_MEMORY=0` switches the feature off and `=shm` keeps it to
`wl_shm`. Both exist to tell the layouts apart when something looks wrong.
With `WINEDEBUG=warn+vulkan` each affected window logs one line, `hwnd …
is presented across devices through host memory (host-dmabuf|host-shm)`.

The same `winewayland.so` carries one more fix, for HDR: an SDR output that
is merely dimmed is no longer reported to Windows as HDR
([HDR](#hdr-what-the-payload-fixes-and-what-winsteam-does)).

### Where the twenty cores go without it

Measured with `perf record -g` on `kwin_wayland` (KWin 6.8.3,
Mesa 26.3.1), the interface forced onto an NVIDIA GPU on the release's own
two libraries, once on `wineland-11.0-20261124` and once on
`wineland-11.0-20261119`. Both went from under 15 % to 1400–1700 % in the
second the first window drew and to 2100–2300 % in the next, where the
watchdog stopped them.

KWin does not fail to show the window, and it does not retry anything. It
copies. For a surface whose buffer belongs to a GPU it does not composite
on, `SurfaceItem::preprocess` calls `MultiGpuSwapchain::copyRgbBuffer` for
every frame, into memory the display GPU can read (`UDmabufAllocator` is in
the same stacks). The copy is drawn with OpenGL, and on the test desktop KWin's
only OpenGL for the NVIDIA card is Mesa's software rasteriser: the
compositor is started with Mesa's EGL alone and is given only the AMD card
(`KWIN_DRM_DEVICES`), which is how a desktop is set up when the NVIDIA card
has to stay free for other uses. So each copy is rasterised on the CPU.
99.5 % of the compositor's samples were in its 32 `llvmpipe` threads (82 %
in shader code compiled at run time, 16 % in Mesa's `libgallium`), all of it
user time, each thread at 26 to 39 % of a core averaged over a recording
that ran into the stop. KWin's own thread used 7 % of one core and spent
the rest waiting for the rasteriser inside `EGLNativeFence`.

That is the whole cost, and it follows the frame rate: the interface
presents 240 to 360 frames a second while it animates, and every one of
them is a full-window software copy. With the payload the compositor is
handed system memory to begin with, and `copyRgbBuffer` is not in the
picture.

What this says about other desktops, by reasoning and not by a run: a
compositor that can use the NVIDIA driver's own OpenGL for that card would
do the same copy on the GPU, and the cost would be of another order. The
payload's path is taken there all the same (it keys on the two devices
being different), and nothing here has measured which is cheaper.

### What was measured

`wineland-11.0-20261124`, the interface on an NVIDIA GPU, both
monitors (240 Hz) on an AMD GPU, KDE Plasma 6.8 on Wayland, Steam as a
Flatpak. Client only, three page changes, 45 s (Big Picture 40 s), sampled
once a second. `kwin_wayland` in percent of one core; the machine has 32.

| Interface | `kwin_wayland` median / highest second | Interface frames per second (median) | Display GPU busy (median) |
|---|---|---|---|
| Software rendering | 17 % / 36 % | not measured | 33 % |
| GPU, stock libraries | about 2500 % from the first frame; stopped by the watchdog after 8 s | | 16 % |
| GPU, payload, `host-dmabuf` | 11–15 % / 18–28 % (four runs) | 234–270 | 23–70 % |
| GPU, payload, `host-shm` | 8 % / 13 % | 236 | 42 % |
| Big Picture, GPU, payload, `host-dmabuf` | 7 % / 10 % | 236 | 38 % |
| Big Picture, GPU, payload, `host-shm` | 7 % / 11 % | 239 | 38 % |

What the payload does not make free: every frame crosses from one GPU to
the other, and the GPU that drives the monitors does that work. The
interface draws at the monitor's refresh rate while it animates, so on a
240 Hz desktop the display GPU is noticeably busier than with software
rendering. A reference for scale: a native window on the display GPU
itself, drawing at the same rate, left it at its idle 18 %. Settings says so
when the selected GPU is not one the desktop is shown on ("Used, but not
natively").

The frame counts in that table are per process, not per window: Wine's
counter adds up every window the interface presents. Read again
with DXVK's own log beside it, the main window presents at the
refresh rate and no faster (240.0 a second at most while its swapchain is in
FIFO mode; with DXVK's limit set to 120 the total read 120, and 150 with the
second window below). The readings of 270 are that window plus one that
presents 30 times a second, and the occasional 350 to 390 are several
windows animating at once. The interface switches its swapchains between
FIFO and IMMEDIATE itself, ten to twenty times a minute. So there is no
unpaced presentation to bind to the compositor's refresh, and the payload
has no patch for it.

### Measured again with a second client

The same machine and build, a second client in a prefix of its own with an
empty library, 80 s a start, nine page changes, read from second 20 on. The
display GPU idles at 10 to 15 % here. Its load while the interface draws
depends first on whether the window is shown at all: four starts, made
while the window was probably under another one (a new window that is not
given the focus opens below the active one), left it at its idle value
whatever the layout, and those are not in the table.

| Interface | Starts | `kwin_wayland` median / highest second | Display GPU busy, median (mean) |
|---|---|---|---|
| Software rendering, no GPU pinned for Steam | 1 | 21 % / 29 % | 46 % (47 %) |
| NVIDIA GPU, release's own libraries, `20261124` | 1 | 2144 % in second 7, stopped | |
| NVIDIA GPU, release's own libraries, `20261119` | 1 | 2272 % in second 7, stopped | |
| NVIDIA GPU, payload, `host-dmabuf` | 3 | 10 % / 14–31 % | 41–44 % (35–45 %) |
| NVIDIA GPU, payload, `host-shm` | 2 | 10 % / 15–16 % | 44 % (47–49 %) |
| NVIDIA GPU, payload, `host-dmabuf`, DXVK limited to 120 frames a second | 1 | 8 % / 13 % | 28 % (33 %) |
| AMD GPU (the display GPU), payload installed | 1 | 9 % / 14 % | 18 % (17 %) |
| AMD GPU, release's own libraries, `20261124` | 1 | 9 % / 14 % | 18 % (17 %) |
| AMD GPU, release's own libraries, `20261119`, three page changes | 1 | 6 % / 27 % | 16 % (16 %) |
| Big Picture, AMD GPU, payload installed | 1 | 11 % / 16 % | 37 % (37 %) |
| Big Picture, AMD GPU, release's own libraries, `20261124` | 1 | 11 % / 23 % | 54 % (55 %) |

What follows from it:

- **`host-dmabuf` stays the layout where `/dev/udmabuf` can be opened.** In
  each of three back-to-back pairs `host-shm` loaded the display GPU the
  same or more (means 20 against 12 with the window covered, 47 against 44
  and 49 against 35 with it shown), and the compositor the same. The
  difference is inside what two identical starts differ by, so the choice
  rests on the design: `host-dmabuf` is imported without a copy.
- **Crossing GPUs costs the display GPU about 25 points here** (44 % against
  18 % for the same interface drawn on the display GPU itself), and half
  the frame rate gave back about half of that in the one pair that tried
  it. So while the interface crosses GPUs WinSteam limits it to 120 frames
  a second (`WINSTEAM_CEF_FRAME_LIMIT`, Settings' "Frame limit across
  GPUs"; 0 for none), for `steamwebhelper.exe` alone: the limit is a
  `[steamwebhelper.exe]` section added at the end of `DXVK_CONFIG`, which
  DXVK applies to that program only, so the games the client starts are
  not limited. Not yet seen in a real session.
- **On the GPU the desktop is shown on, nothing needs replacing.** The
  release's own libraries ran clean there on both builds, in desktop mode
  and in Big Picture. This is the path a machine with one GPU takes. It was
  seen on one pair of GPUs only, by sending the second client to the display GPU
  for one start at a time.
- **A game is not slower either way.** Sekiro (its engine holds 60 frames a
  second) through `winsteam-game.sh`, two starts on the release's own
  libraries with the software interface and two with the payload and the
  accelerated one, 67 s each after loading: 60.00 frames a second in all
  four, Wine's count (read every second and a half) within 59.56 to 60.42
  on either side, the game's GPU at 14.5 to 15.0 % busy. A capped game cannot show a small
  difference in rate; it would have shown stutter.

Not measured: other pairs of GPUs, other compositors, a machine with one
GPU, an uncapped game, frame times within a second (MangoHud loaded and
wrote no log), and how the interface feels to a person; the numbers above
are rates and loads.

### Which builds get the payload

It was built for `wineland-11.0-20261124`, recorded in
`data/wine-cross-gpu-cef/built-against`; `data/wine-cross-gpu-cef/provenance`
has the base commit, the container image, the flags and the checksums, and
`source/wine-cross-gpu-host-memory-*.patch` is the change itself, on top of
the release's own Wine source. It is the generic x86-64 build, valid in the
x86-64-v3 layout as well.

A build gets the payload only if it is that release and still measures as it
did. `winsteam_compat.py` fingerprints four crossings the two libraries make
into the release around them:

| Component | What is hashed |
|---|---|
| `pe_syscalls` | name, ordinal and syscall number of every `win32u.dll` export |
| `win32u_exports` | what the stock `win32u.so` defines |
| `cross_driver_demand` | what every other unix library takes from `win32u.so` |
| `ntdll_exports` | what `ntdll.so` defines |

`compat-fingerprint` holds the value the payload fits (`6b34013a1dde4df8…`)
and, beside it, the release it was measured on; `compat-components.json` has
its breakdown, so a mismatch can name what moved. Both have to match: the
build's `version` file must name that release, and the tree must measure that
fingerprint.

The fingerprint alone is not enough.
`wineland-11.0-20261119` measures exactly what `20261124` does and is 33 Wine
commits older. With the payload of the one installed in the other, the Steam
client took about 12 GB of memory a second from its first window on and never
drew one; with its own two libraries the same build started normally (3.7 GB,
sign-in window drawn). The fingerprint sees symbols and syscall numbers. It
cannot see what the two libraries expect of the Wine around them. One such
thing, found by reading the two sources and not isolated by a run: the table
of Vulkan instance functions is generated from `vk.xml` and sits inside a
structure that `win32u.so` and the release's own `winevulkan.so` both use, and
`20261124` has one entry more in it (84, from Vulkan headers 1.4.363) than
`20261119` (83, from 1.4.357), so every entry after the new one is one place
off between the two libraries.

So a release the payload was not built for is skipped, whatever it measures,
and uses what it can do by itself: the interface on a GPU the desktop is
shown on, or software rendering. To give it the payload, rebuild the payload
from the patches on that release's own source (the whitelist-wineland skill
has the commands) and update both files. A build that already carries the
payload and is not its release fails `check`, and with it the launch gate:
"the cross-GPU CEF payload is installed in a build it does not fit …
reinstall this Proton build". The `cachyos-wineland-11.0-20260713.*` builds
measure differently and are not supported any more.

WinSteam carries one payload, for the newest release it was built for.
An older build on the whitelist runs
without it. The rebuild was rehearsed for `wineland-11.0-20261119`
and is not shipped: the three patches applied to its Wine commit unchanged,
the two libraries built in the release's SDK container in under half a
minute (as did the control build of the unpatched source, whose dynamic
symbols equal the release's), and a client started on it with the interface
on the NVIDIA GPU presented every window through host memory (`host-dmabuf`)
with `kwin_wayland` at 11 to 13 % (median) and the session's memory flat at
3.3 to 3.5 GiB. So a new release costs minutes when the patches still apply.

When the payload moves to a newer release, a build that got the earlier
payload from an earlier WinSteam still holds it. `active` is false for it,
and nothing here can verify it any more, so `apply` puts the build's own two
libraries back from the `*.winsteam-orig` copies ("removed an earlier
cross-GPU CEF payload from …") and `check` fails until that has happened. The
launch gate applies and checks again, so the build's next start is on its own
libraries. Updating to the release the payload was built for brings the
payload back.

### Modes

| Mode | What it does |
|---|---|
| `apply` | Fits: installs the two libraries and keeps the release's as `*.winsteam-orig`. Does not fit: puts the release's own back if an earlier payload is in their place, then prints `not installed` (the build draws the interface across GPUs by itself) or `skipped` (it does not), exit 0 |
| `check` | Fits: the payload must be installed, else exit 1. Does not fit: exit 0, or exit 1 while an earlier payload is still in the build |
| `active` | Exit 0 only when the two installed libraries are byte-identical to the payload. Prints nothing |
| `usable` | Exit 0 when GPU acceleration can take effect in the build at all: the payload is installed, or the build draws the interface from any GPU by itself. Prints nothing |

This payload found in a build it does not fit is an error, whichever mode
asks. An earlier payload is told from it by the bytes: two libraries that are
neither this payload nor the copies kept beside them.
"Installed" is always the byte comparison: the payload is built from the
release's source and carries every string the release's library has.

### What reads `usable` and `active`

`winsteam/compat.py` decides how the interface is rendered, and reads the
same files `usable` and `active` compare. `winsteam-cef.sh` asks it on every
client start (`winsteam_gpu.py cef-resolve`), and `winsteam-game.sh`, the
launcher's GPU alignment and Settings ask the same code. With
`WINSTEAM_CEF_MODE=gpu`:

1. **`usable` fails**: software, "the cross-GPU CEF payload is not installed
   in … and that build cannot do without it".
2. **The interface GPU is known not to be one the desktop is shown on**
   (`winsteam_gpu.py drives-display`), or Steam's Flatpak overrides pin
   rendering to another GPU than the selected one (`pinned-elsewhere`, also
   when the desktop cannot be asked), **and `active` fails**: software, with
   the reason.
3. Otherwise GPU acceleration. If case 2 applied and `active` succeeded, the
   decision line ends "shown through system memory (…)".

Big Picture (`-gamepadui`, `-bigpicture`, `-tenfoot`) follows the same rules:
on the GPU the desktop is shown on it ran clean on the release's own
libraries ([the second measurement](#measured-again-with-a-second-client)),
and across GPUs it is rule 2.

`WINSTEAM_CEF_FORCE_GPU=1` waives rules 1 and 2, for measuring them. Do not
set it on a build without the payload unless a watchdog is running: the
desktop stutters within a second.

### HDR: what the payload fixes and what WinSteam does

Measured with a small D3D11 program that lists what Windows reports for each
monitor and creates an HDR10 and an scRGB swapchain, with `WAYLAND_DEBUG` and
Wine's traces on:

- **Windows was told HDR was on for an SDR monitor.** The release counts an
  output as HDR when its peak is above its reference white, and KWin lowers
  an SDR output's reference white with the brightness setting, so any SDR
  monitor below full brightness looked like HDR and a game switched to HDR10
  on an SDR desktop. The payload's `winewayland.so` compares the output's
  target peak with the panel's EDID peak instead. After it: desktop in SDR,
  both monitors report sRGB, 8 bit; HDR on for one, that one reports HDR10,
  10 bit, and the other does not.
- **The game opens on the monitor in HDR.** `winsteam-game.sh` makes the
  first output that is in HDR the session's primary monitor
  (`WAYLANDDRV_PRIMARY_MONITOR`), which is where a fullscreen game opens. A
  value set by the user wins. Without an HDR output, `run-winsteam-safe.sh`
  passes the desktop's primary monitor, which the release asks for itself
  but from inside Steam's runtime, where the answer never arrives. An HDR10
  swapchain does not need Wine's primary monitor: the test program got one
  on the other monitor of two in 29 of 30 runs, in either arrangement.
- **The game is told HDR is on.** A Direct3D 12 game with its HDR setting on
  automatic stayed in SDR on an output in HDR until `DXVK_HDR=1` was set. A
  launch with an output in HDR sets it, unless the game's environment or the
  global one already names `DXVK_HDR` or `DXVK_NO_HDR`.
- With these in place the compositor received a PQ, BT.2020 image description
  for the HDR10 swapchain (primaries 6, transfer function 11, the
  application's mastering metadata) and an scRGB one for the half-float
  swapchain, from the NVIDIA driver's own presentation path.
- **Rarely an HDR10 swapchain comes up sRGB**: 2 of 34 runs of the test
  program. The cause is not known.

One game was looked at on the panel with `DXVK_HDR=1` set: its HDR picture
was right.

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
`cef_gpu: true`: the payload was built against it and fits both of its
variants (`x86_64_v3` and `x86_64` measure the same fingerprint), and it
also draws across GPUs without one.
`cef_gpu` is about the build. Whether acceleration is used on a given machine
is decided at each start (see [What reads `usable` and `active`](#what-reads-usable-and-active)). The
three indexed `cachyos-wineland-11.0-20260713` builds
are `incompatible` in this release: their D7VK is v2.0 (`d849777d4a`) and the
module 40 payload is now built from v2.3. Module 10 does not go into them
either (one of its four hunks no longer matches their `proton`), and the CEF
payload, rebuilt for `wineland-11.0-20261124`, fits none of them.

New releases are measured case by case with the `whitelist-wineland` procedure,
skill (`winsteam_compat.py index-add INDEX TAG TOOL_DIR` writes the entry and
prints the verdict, with the payload as "fits", "was not built for it" or "does not
fit").
The index is a hint and nothing more: the patch modules ignore it and
measure whatever tree they were actually pointed at.

### How a build measured later reaches an install

The copy of the index under `patches/` ships with WinSteam. A newer one is
read from `WINSTEAM_COMPAT_INDEX_URL`, by default this file on the default
branch of WinSteam's repository
(`$WINSTEAM_GITHUB/$WINSTEAM_SELF_REPO/raw/HEAD/patches/compat-index.json`),
and kept in the cache directory. The fetched copy wins per build, in both
directions: it can add a build, and it can take one off the list. A build it
does not name keeps the shipped verdict.

- **When it is asked.** `winsteam-update.sh check` and `update` ask, at most
  once a day; a failed attempt counts, so a machine that is offline tries
  once a day too. The launcher runs `check` in the background after it
  opens, and the setup wizard runs `winsteam-update.sh index --daily` the
  same way, so no window waits for the answer. Settings → the build check
  asks when its button is pressed, and waits up to ten seconds. `list` never
  asks, and nothing that starts Steam or a game does.
- **What is accepted.** What arrives replaces the cached copy only when it
  is an index (not half a download, and not a sign-in page sent with 200)
  and was measured against the patches installed here. The index names them
  in `patchset`: one digest of the proton patch, the D7VK commit of the
  overlay payload, and the lines of `compat-fingerprint` (each a
  fingerprint and a release; `winsteam_compat.py index-patchset`). An index is a list of measurements,
  and they are only true of the patches they were taken with, so a copy that
  names other patches is not read: not one fetched before an upgrade, and
  not the published one once the patches on the default branch have moved
  on. `index-add` writes the name, and drops entries a file holds under
  another name, because they would have to be measured again.
- **Tags.** A build's tag has to look like a release name (letters, digits,
  `.`, `_`, `+`, `-`, at most 128 characters). Anything else in an index is
  not read.
- **Seeing it.** `winsteam-update.sh index` prints the address, when it was
  last asked, and whether the fetched copy is in use. `index --refresh` asks
  now and says how it went: exit status 0 when the cached copy is as new as
  the address has, 1 with the reason when nothing was fetched or what came
  was refused, 3 when fetching is off.
- **Turning it off.** `WINSTEAM_COMPAT_INDEX_URL=off` (in the config file or
  the environment). Nothing is asked, and a copy fetched earlier is not read
  either.
- **Newer than the list.** The list can end up without the installed build:
  it was installed while a fetched copy offered it and that copy is not read
  any more, or a published index took it off. "The newest whitelisted build"
  is then older than what is installed, and an older build is not an update:
  `check` says "nothing newer" (and why the installed build is not listed),
  and `update` with no tag changes nothing. Named, the older build is still
  installed (`update TAG`), and when the installed one is measured
  incompatible `update` moves to the newest whitelisted build and says so.
  Builds are ordered by the build epoch the index records, not by tag.
- **An entry's `reason`** names every required module that does not fit, in
  module order, joined with "; ".

After changing any of the three things `patchset` is made of, every build in
the shipped index has to be measured again with `index-add`; a test compares
the name in the index with the patches in the tree and fails until then.
`WINSTEAM_IGNORE_COMPAT_INDEX=1` lets `winsteam-update.sh` download a build
the index does not whitelist, and the modules then decide. A build they
refuse is not left installed (see [Running the modules](#running-the-modules)).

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
`data/`: the two D7VK patches the module 40 payload is built with, the
`wine-cross-gpu-host-memory-*.patch` series the module 30 payload is built
with (on the Wine commit named in `data/wine-cross-gpu-cef/provenance`), and
the upstream submission of the native-Steam proton change. Setup applies the
runtime forms because the compatibility tool is installed as a prebuilt
release rather than built from source on the user's machine. `source/` is
not installed by the package.

## Steam Input and raw HID

Whether the Windows client gets Steam Input for a controller depends on one
thing: the controller has to reach Windows as a raw HID device. WinSteam
passes a list of such devices to every session (`PROTON_ENABLE_HIDRAW`), and
builds it from two sources:

- **Steam Input devices, automatically.** Every device the kernel's
  `hid-steam` driver is bound to when the session starts, and every product
  that driver's module says it binds (read from the running kernel's
  `modules.alias`), so that a controller plugged in later is covered too. No
  vendor or product is listed in WinSteam. `WINSTEAM_HIDRAW_AUTO=0`
  (Settings, "Controllers (raw HID)", the first checkbox) turns this off.
- **The user's own list**, `WINSTEAM_HIDRAW`: the rows ticked in the same
  Settings section, for any other controller that needs raw HID.

`winsteam_hid.py raw-list` prints the list a session would use and where each
entry came from; `run-winsteam-safe.sh` runs it and prints the same as its
`raw hid:` line. A `PROTON_ENABLE_HIDRAW` set for one game is joined with the
list, not replaced by it. Wine reads the variable into a 1024-character
buffer and ignores a longer value altogether, so products that are not
plugged in are left off first when the list would not fit.

Measured on `wineland-11.0-20261124` with Sekiro (814380), the
host's `hid-steam` bound to the controller, and a configuration with nothing
ticked:

| | switch off (the default before) | automatic (the default now) |
|---|---|---|
| Controller on its puck (`28de:1304`), on at start: HID devices the client opens | 1: the vendor interface `MI_06` | 5: `MI_02`..`MI_05` (collection `COL03` of each) and `MI_06` |
| `logs/controller.txt` | `Docked slot = true`, controller 0 `disconnected` | controller 0 `wireless_established`, `Steam Controller reserving XInput slot 0` |
| `config/virtualgamepadinfo.txt` | 0 bytes | slot 0: `Steam Controller`, `0x28de`/`0x1302`, `type=steam` |
| Per-game layout | loaded for no controller | loaded for controller 0 when the game takes focus, the desktop layout when it loses it |
| In the game | no Steam button, no trackpad | sticks, buttons and the right trackpad work; the Steam button opens the overlay |
| Controller switched on after the client started | no new line in the client's log | switched on 26 s in: established, layout loaded, Steam button logged |
| Controller on a cable (`28de:1302`), plugged in at start | the client finds no controller device at all | opened "via USB", XInput slot 0 reserved, layout loaded |
| Cable plugged in while the session was up | not run | opened two seconds after the kernel saw it |

With the switch off a game can still get a gamepad, which is why a game
answering the controller is not evidence of Steam Input. winebus registers
the controller on its own as `WINEBUS\VID_28DE&PID_1304`, "Wine XInput
compatible device", and the game reads it through XInput. The client never
learns of it: no layout, no Steam button, no gyro. The firmware can also act
as a mouse and keyboard without any driver ("lizard mode": every slot
interface carries Mouse and Keyboard top-level usages), which is how The
Longest Journey (6310) followed the pads while the client
logged the controller as disconnected. The check that Steam Input is live is
the client's own log and `virtualgamepadinfo.txt`, as in the table.

The controller interfaces are hidden without the entry because winebus does
not hand a hidraw mouse or keyboard to Windows as raw HID unless told to
("Ignoring unsupported %04X:%04X hidraw mouse/keyboard" in
`dlls/winebus.sys/main.c`; the string is in this build's `winebus.sys`). With
the entry each interface reaches Windows as three HID collections, and the
client opens the vendor one.

Nothing has to change on the host. `winedevice.exe` opens the controller's
hidraw nodes with or without the entry, and `hid-steam` gives the controller
up while they are open: two seconds into a session it logs `Steam Controller
'<serial>' disconnected` and removes its gamepad and motion-sensor input
nodes, and it logs `connected` and registers them again a few seconds after
the session ends.

The list is scoped to the controllers on purpose. `WINSTEAM_HIDRAW=1` makes
every HID device raw HID, and a game that enumerates HID at startup then
walks all of them.

A legacy title is not slowed by the list. Max Payne (12140) under D7VK,
through `overlay-harness.py`, passed with the automatic list and with the
switch off, and reached its renderer in the same time: the game process
16.0 s after launch in both, and D7VK's `ddraw.dll` mapped 17.5 s and 17.3 s
after the process started (17.2 s in an earlier run, when the list was
empty). With the list, the client had the controller established during the
run and loaded a layout for the game when it took focus, so the earlier
conclusion that per-game Steam Input cannot be reached for DirectDraw titles
was a consequence of the empty list; whether input then arrives in such a
game was not tried by hand.

What the rule cannot do: a controller the running kernel has no `hid-steam`
support for (a new model on an older kernel, where it binds to `hid-generic`)
is not recognised, and takes a tick in Settings as before. A kernel with
`hid-steam` built in has no entry in `modules.alias`, so there only the
devices plugged in at session start are covered.

Gyro works: in Stellar Blade (3489700), with a layout that maps gyro to the
mouse, tilting the controller moved the camera (wired, controller firmware
4.04, nothing ticked).

A firmware update of the controller cannot be done from the Windows client.
It offers one, and the puck's own update goes through over HID. For the
controller the client then shows "Plug in Steam Controller" and stays there:
the controller restarts as `28de:1005`, "Steam Controller Bootloader", a USB
serial device (`cdc_acm`, `ttyACM0`), and winebus passes HID devices only, so
the client logs nothing for it. The bootloader leaves the bus after 20 s
with nothing flashed, and the controller comes back as it was when switched
on. The Linux client flashes it in those 20 s (3.07 to 4.04 here). This
could not happen while the list was empty, because the client never saw the
controller.

Not measured: a controller over Bluetooth; a kernel without `hid-steam` for
the controller; the puck together with the controller on the new firmware
(the puck was updated, the runs after that were wired); whether Wine's own
XInput device and Steam's virtual gamepad both reach a game. With the
entry the client also lists the puck's `MI_06` as a second controller
("Controller 4") that stays disconnected, and logs
`BYieldingCompleteSteamControllerRegistration ... Invalid Parameter`;
neither affected input.

## Switches of the scripts

Set in the environment of the command, or given as an argument.

| Script | Switch | What it does |
|---|---|---|
| `winsteam-game.sh APPID` | `FORCE_RESTART=1` | A session that is up with another game's environment is stopped and started again with this game's |
| | `NO_LAUNCH=1` | Sets the session up and does not start the game |
| | `FORCE_INSTALL_STATE=1` | Starts a game whose install is not ready; without it such a start ends with exit code 5 |
| `gen-game-shortcuts.sh` | `DRY_RUN=1` | Lists what would be written, and with `PRUNE=1` what would be removed |
| | `PRUNE=1` | Removes the generated entries of games that no library holds any more |
| | `CLEAN=1` | Removes the generated entries and exits |
| `install-prefix-graphics.sh` | `DRY_RUN=1` | Prints what would be set and changes nothing |
| `winsteam-stop.sh` | `--force` | Skips the clean exit |
| | `--status` | Reports what is running and changes nothing |
| `winsteam-cef.sh` | (run directly) | Prints how the Steam interface would render, and the rule that decided it |

A game inherits the environment `steam.exe` started with, so one Steam
session carries one game's settings: `winsteam-game.sh` starts the client
with them and then starts the game in it.
