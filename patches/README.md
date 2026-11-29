# Compatibility patches

`reapply-wineland-patches.sh` runs the `[0-9][0-9]-*.sh` modules here in file-name order. Each gets a mode and the Proton directory, keeps its payload under `data/`, and is safe to run again.

| Module | What it does | Required |
|---|---|---|
| `10-proton-native-steam.sh` | Completes `PROTON_NATIVE_STEAM` in the `proton` script for the way WinSteam starts the client | yes |
| `30-wine-cross-gpu-cef.sh` | Lets the Steam interface be drawn on a GPU the desktop is not shown on | no |
| `40-d7vk-steam-overlay.sh` | Gives D7VK a Vulkan loader order the Steam overlay can use | yes |

The base is [proton-salkim](https://github.com/nanomatters/proton-salkim). No file names a target build: setup installs the newest build on the whitelist.

## Running the modules

    reapply-wineland-patches.sh [TOOL_DIR]                      apply
    reapply-wineland-patches.sh --check [TOOL_DIR]              verify the build and the prefix
    reapply-wineland-patches.sh --check --tool-only [TOOL_DIR]  verify the build alone

- `TOOL_DIR` defaults to the configured build. `winsteam-update.sh update` applies the modules to every build it installs.
- A build a module refuses is not left installed: `update` removes the tree, puts back the copy it moved aside and leaves `WINSTEAM_TOOL` as it was.
- `--check` asks every module and names each one that fails. Applying stops at the first.
- The launch gate and setup ask `--check --tool-only`: after an upgrade the prefix holds the previous build's files until the client has started once.
- `WINSTEAM_PATCH_DIR` names another module directory. The tests use it.

## Module 10: the native-Steam proton patch

proton-salkim supports `PROTON_NATIVE_STEAM=1` itself. WinSteam starts the client through the Steam Linux Runtime entry point, and on that path the stock script still does four things. `data/wineland-local-proton.patch` guards each behind the same variable:

1. Prefix setup copies `SteamService.exe` over the client's `steam.exe` on every start.
2. `run()` registers the process with a running Steam client, and the process is a Steam client.
3. The launch goes through the builtin `steam.exe` stub, which forwards to the Linux client. The patch runs the real `steam.exe`.
4. Under Wayland the script sets `DISABLE_VK_LAYER_VALVE_steam_overlay_1=1`, which also switches off the Windows client's own Vulkan overlay layer in every game it starts.

- `apply` keeps the stock script as `proton.orig`, checks that the result parses, and restores the original on failure.
- "Patched" means the marker `bypassing (the )?builtin steam\.exe stub`. The string `PROTON_NATIVE_STEAM` proves nothing: stock builds contain it.
- `check` passes only when the whole current patch un-applies cleanly, so a build patched by an older WinSteam is found and patched again.

## The Steam Linux Runtime

Proton starts through the runtime's `_v2-entry-point`. The Steam library is shared with the Windows client, which can update a Linux-only app to nothing. `winsteam-runtime.sh` keeps a copy in `<Steam>/winsteam-runtime/`, outside `steamapps/`.

- `ensure` copies the library's runtime when it is intact, else downloads Valve's build and checks it against `SHA256SUMS`. It runs before every client start.
- `update` replaces the copy with Valve's current build. An install is assembled beside the copy and swapped in only when complete.
- `steam-runtimes.tsv` maps the app id a build asks for (`require_tool_appid`) to its directory and download index.
- The other Linux-only tools are moved to a library only the Linux client knows (`winsteam/tools_library.py`).

## Module 30: the cross-GPU payload (optional)

A `win32u.so` and a `winewayland.so` that replace the release's own. With them the Steam interface can be GPU-accelerated on a GPU other than the desktop's without loading the compositor. Without them WinSteam keeps acceleration to a GPU the desktop is shown on, or renders in software.

- When the render GPU is not the compositor's, swapchain images live in a sealed memfd imported through `VK_EXT_external_memory_host`. The compositor gets it as a udmabuf (`host-dmabuf`, where `/dev/udmabuf` can be opened) or as a `wl_shm` buffer (`host-shm`).
- Same-GPU presentation and game windows are unchanged. So is the wineserver protocol.
- `WINE_MANAGED_HOST_MEMORY=0` switches it off, `=shm` keeps it to `wl_shm`. `WINEDEBUG=warn+vulkan` logs the layout per window.
- Across GPUs the interface is limited to 120 frames a second (`WINSTEAM_CEF_FRAME_LIMIT`, 0 for none), for `steamwebhelper.exe` only.
- The payload fits one release, named in `data/wine-cross-gpu-cef/built-against`. A build gets it only when it is that release and has the fingerprint in `compat-fingerprint` (`winsteam_compat.py check TOOL_DIR`). An equal fingerprint on another release is not a fit.
- `data/wine-cross-gpu-cef/provenance` records the Wine commit, the SDK image, the flags, the build steps and the checksums. The patches are in `source/`.

| Mode | What it does |
|---|---|
| `apply` | Fits: installs the two libraries and keeps the release's as `*.winsteam-orig`. Does not fit: puts the release's own back if an earlier payload is there, exit 0 |
| `check` | Fits: the payload must be installed. Does not fit: fails only while an earlier payload is still in the build |
| `active` | Exit 0 when the installed libraries are byte-identical to the payload |
| `usable` | Exit 0 when acceleration can take effect in the build: the payload is installed, or the build draws across GPUs by itself |

`winsteam/compat.py` decides how the interface renders at every client start, and `winsteam-cef.sh` prints the decision. With `WINSTEAM_CEF_MODE=gpu` it falls back to software when `usable` fails, or when the interface GPU is not one the desktop is shown on and `active` fails. Big Picture follows the same rules. `WINSTEAM_CEF_FORCE_GPU=1` waives both rules; on a build without the payload the desktop then stutters.

HDR:

- The payload's `winewayland.so` no longer reports a dimmed SDR output as HDR.
- `winsteam-game.sh` makes the first output in HDR the session's primary monitor (`WAYLANDDRV_PRIMARY_MONITOR`). A value set by the user wins.
- A launch with an output in HDR sets `DXVK_HDR=1`, unless the environment already names `DXVK_HDR` or `DXVK_NO_HDR`.
- Rarely an HDR10 swapchain comes up sRGB. The cause is not known.

## The whitelist

`compat-index.json` lists the measured builds. The wizard, Settings and `winsteam-update.sh` offer only those it records as `supported`.

| Field | Question | Decided by |
|---|---|---|
| `status` | Does WinSteam work on this build? | `winsteam_compat.py works TOOL_DIR`: module 10 applies, and the build's D7VK is the commit the module 40 payload was built from |
| `cef_gpu` | Can interface acceleration take effect in this build? | The module 30 payload fits, or the build draws across GPUs without it |

- `winsteam_compat.py index-add INDEX TAG TOOL_DIR` measures a build, writes its entry and prints the verdict.
- The modules ignore the index and measure the tree they are given.
- A newer index is fetched from `WINSTEAM_COMPAT_INDEX_URL` (by default this file on the repository's default branch), at most once a day, by `winsteam-update.sh check` and `update`, the launcher and the wizard. `=off` disables the fetch.
- A fetched index is read only when its `patchset` names the patches installed here (`winsteam_compat.py index-patchset`). It can add a build or take one off the list.
- `winsteam-update.sh index` shows the address and the state. `index --refresh` asks now.
- `WINSTEAM_IGNORE_COMPAT_INDEX=1` lets `winsteam-update.sh` download an unlisted build. The modules then decide.
- After a change to the proton patch, the D7VK commit or `compat-fingerprint`, every build in the index is measured again. A test fails until then.

## Module 40: the D7VK Steam overlay

For DirectDraw and Direct3D 3 to 7 titles the overlay composites in D7VK's Vulkan present path. `winsteam_renderer.py` stages the Khronos loader as `vulkan-1.dll` beside the game, and the loader inserts Valve's overlay layer. Stock D7VK probes `winevulkan.dll` first, so the module installs a D7VK `ddraw.dll` rebuilt with that order swapped (`source/d7vk-vulkan-loader-order.patch`) and with present counters at debug level (`source/d7vk-present-log.patch`).

- Never stage the loader as `winevulkan.dll`: wined3d loads that name in the same process and deadlocks.
- A file named `d3d9.dll` in the prefix must be byte-identical to the DXVK build Proton installs. `check` compares the hashes.
- The payload fits only the D7VK commit it was built from (`data/d7vk-steam-overlay/provenance`). `apply` and `check` refuse a build with another D7VK, and such a build is `incompatible` in the index.
- A new D7VK needs a rebuilt payload: follow the recipe in `provenance`, update its checksum and commit, replace `ddraw.dll`. The script does not change.
- `--tool-only` skips the prefix comparison.
- The module removes the older forked payload (a split `d3d9.dll`) wherever an earlier WinSteam left it.

There is no module 20: DXVK has built its DXGI entry points hot-patchable since 3.1.

## `source/`

The source form of what ships in `data/`: the two D7VK patches, the three Wine patches of module 30, and the upstream submission of the proton change. The package does not install it.

## Steam Input and raw HID

The Windows client gets Steam Input for a controller only when the controller reaches it as a raw HID device. WinSteam passes a list (`PROTON_ENABLE_HIDRAW`) to every session:

- Every device the kernel's `hid-steam` driver is bound to, and every product that driver's module says it binds. `WINSTEAM_HIDRAW_AUTO=0` turns this off.
- The rows ticked in Settings (`WINSTEAM_HIDRAW`).
- A `PROTON_ENABLE_HIDRAW` set for one game is joined with the list.

`winsteam_hid.py raw-list` prints the list and where each entry came from.

- A controller the running kernel has no `hid-steam` support for needs its row ticked.
- With `hid-steam` built into the kernel, only devices plugged in at session start are covered.
- A game that answers the controller is no evidence of Steam Input: Wine offers the controller as an XInput pad by itself. The client's `logs/controller.txt` and `config/virtualgamepadinfo.txt` show whether Steam Input is live.
- Controller firmware is updated from the Linux client. The Windows client offers the update and cannot finish it.
- Bluetooth was not tried.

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

A game inherits the environment `steam.exe` started with, so one Steam session carries one game's settings.
