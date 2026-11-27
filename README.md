<p align="center">
  <img src="winsteam-logo.svg" width="440" alt="WinSteam">
</p>

<p align="center">
  Run the <b>Windows</b> Steam client on Linux, natively on Wayland, with the
  Steam overlay and Steam Input working.
</p>

<p align="center">
  <img src="assets/launcher.png" width="900" alt="The WinSteam launcher">
</p>

## Why

A native Wayland session has less input delay and more FPS than XWayland. The
catch has always been that you give up the Steam overlay and Steam Input to get
it. WinSteam gives you both at once.

Steam Input works with current hardware too, including the Steam Controller 2
released earlier this year, with nothing to set up: a controller the kernel's
`hid-steam` driver handles is handed to Windows Steam automatically. Big
Picture mode works, and so does the in-game overlay inside Big Picture.

It runs on [proton-salkim](https://github.com/nanomatters/proton-salkim)
(formerly Wineland, `nanomatters/proton-cachyos`), wrapped in a setup process
that does the whole thing for you.

<p align="center">
  <img src="assets/wizard-welcome.png" width="820" alt="The setup wizard">
</p>

## What upstream does, and what WinSteam adds

Two things WinSteam used to carry are upstream now. proton-salkim supports
running the Windows Steam client itself (`PROTON_NATIVE_STEAM=1`) in its
stable releases since `wineland-11.0-20261119` and `20261124`. DXVK has built
its DXGI entry points hot-patchable since 3.1
([doitsujin/dxvk#5832](https://github.com/doitsujin/dxvk/pull/5832),
contributed from this project), which is what the overlay hooks in D3D10, 11
and 12 games, so WinSteam no longer modifies DXVK.

What WinSteam adds over a stock proton-salkim build:

- **Setup.** A wizard that installs the build, creates the prefix, installs
  the Windows client and adopts your existing library.
- **The launch path.** WinSteam starts the client through the Steam Linux
  Runtime, where stock `proton` still overwrites the client's `steam.exe`,
  routes the launch through its builtin Steam stub, and switches off the
  Windows client's Vulkan overlay layer. A small patch to the `proton` script
  completes `PROTON_NATIVE_STEAM` there. WinSteam also keeps its own copy of
  the runtime, because the Windows client deletes the one in the shared
  library whenever Valve updates it.
- **Per-game settings in one launcher**, with environment variables
  validated against the renderer each game uses.
- **HDR switching.** proton-salkim enables HDR in a game when the monitor's
  desktop HDR is on. WinSteam turns desktop HDR on for the chosen output when
  the game starts and back off when it exits; an output that was already in
  HDR before the game is left on. An output that cannot be
  switched (not plugged in, or one the desktop shows nothing on) is named in
  the game editor as soon as it is ticked, and Play asks before launching
  with it.
- **The session does not depend on the launcher window.** Closing the
  launcher with "Close WinSteam Anyway" leaves Steam and the game running,
  and HDR and the GPU profile are still put back when the session ends.
  Where there is a systemd user manager, the launch runs in a scope of its
  own, so a desktop that ends an application's leftover processes with its
  window does not end it either; when `systemd-run` cannot make the scope,
  the launch is started without one and the Run Log says so. What
  the launch printed is kept in the log directory
  (`winsteam-launcher-game.log`, `winsteam-launcher-client.log`), and a
  launcher opened while such a launch runs shows what it prints from then
  on. The client first-time setup starts for the sign-in is started the
  same way (`winsteam-wizard-client.log`); setup can also be finished
  without signing in, and Windows Steam then asks for it when it starts.
- **The desktop's primary monitor.** A game opens on the monitor Plasma or
  GNOME calls primary, where Wine by itself takes the one at the top-left
  corner. `WAYLANDDRV_PRIMARY_MONITOR`, per game or global, still wins.
  Hyprland and Sway have no primary monitor, so nothing changes there.
- **The overlay in DirectDraw and Direct3D 3-7 games**, through D7VK. No
  upstream build has this. Native Vulkan games get the overlay through a
  staged Khronos loader.
- **Per-game Steam Input.** Each game runs under its real AppID inside the
  Windows client, so its controller layout applies. A Steam Controller, on
  its wireless puck or on a cable, is passed to the Windows client as a raw
  HID device by default, including one that is plugged in or switched on
  after Steam has started. Settings, "Controllers (raw HID)", has the switch
  and takes any other controller that needs the same. Without it a game only
  sees a plain gamepad, with no layout, no trackpads and no Steam button.
- **Older games.** Renderer detection, per-game renderer configs and
  DirectX wrapper staging.

## Worth knowing

- Non-Wayland Steam support is not the focus and may not be as good.
- The overlay may not work in some 32-bit games.

Everything else should just work.

## Known issues

As of 0.2.0 on `wineland-11.0-20261124`. The measurements behind each one are
in [the 0.2.0 release notes](https://github.com/anishgoyal1108/winsteam/releases/tag/v0.2.0).

- **Steam Input is automatic only for controllers your kernel's `hid-steam`
  driver handles.** That driver is how WinSteam recognises one. A controller
  newer than the kernel (it then shows up under a generic driver) is not
  passed on its own: tick its row under Settings, "Controllers (raw HID)".
  A controller over Bluetooth was not verified.
- **Update a Steam Controller's firmware from the Linux Steam client, not
  from Windows Steam.** Windows Steam offers the update, and the puck's goes
  through, but for the controller itself it then waits on "Plug in Steam
  Controller" for good: the controller's bootloader is a USB serial device,
  and Wine passes only HID devices to the client. Nothing is flashed, and
  the controller starts normally again when switched on. Quit WinSteam and
  run the update from the Linux client. Mind the next point when you do.
- **The Linux Steam client changes Windows games in a shared library.** For
  games played recently it does so as soon as it logs on: one without a
  Linux build loses its files, one with a Linux build is switched to it.
  Windows Steam puts the second kind back by itself at its next start; the
  first kind needs "Verify integrity of game files" in Windows Steam. A
  game with a Proton mapping of its own in the Linux client is left alone,
  so WinSteam writes one (Proton Experimental, `WINSTEAM_LINUX_MAPPING_TOOL`
  names another) for each game it starts that has none, while the Linux
  client is not running; config.vdf is backed up once first, and Settings,
  "Remove WinSteam's Proton mappings", takes back the ones it wrote.
- **GPU acceleration of the Steam interface across two GPUs is not free.**
  The interface renders on the CPU by default. If you turn acceleration on
  and pick a GPU that none of your monitors is on, the supported build
  (`wineland-11.0-20261124`, with WinSteam's cross-GPU patch, module 30)
  hands each frame to the other GPU through system memory. The desktop stays
  smooth (the compositor used 11 to 15 % of one CPU core where it used 26 of
  32 cores without the patch), Big Picture included, but the GPU that drives
  your monitors works harder while the Steam window is animating, and
  Settings says so. To keep that down, the interface is limited to 120
  frames a second while it crosses GPUs (Settings, "Frame limit across
  GPUs"; games are not limited). On a build the patch was not made for, WinSteam renders
  on the CPU in that situation, and says why. Big Picture follows the same
  rules as desktop mode: on the GPU your monitors are on it is accelerated
  with or without the patch. Measured on
  one machine (RTX 5090 rendering, RX 9060 XT displaying, KDE Plasma);
  `patches/README.md` has the numbers.
- **In-game HDR works on the monitor ticked for it.** WinSteam makes the
  first ticked monitor that is in HDR the game's primary monitor for the
  session, because on this build a game only gets an HDR10 picture on its
  primary monitor. Checked with a test program and by the game's own request
  for HDR10, not by eye.
- **Launch arguments live in Steam's own launch options.** WinSteam writes a
  game's arguments there when it starts the game, and empties them again at
  the next start of Steam once you have emptied the arguments in the
  launcher. It only takes back what it wrote itself: an option you typed
  into Steam, or changed there afterwards, is left alone. Arguments an older
  WinSteam wrote are recognised when they still match the launcher's.
- **Steam's Flatpak overrides beat a game's GPU choice.** If Steam is a
  Flatpak and its overrides set GPU variables such as `DRI_PRIME`, every game
  renders on the GPU they name, whatever the game is set to. WinSteam warns
  when an override steers a game to another GPU than the one chosen: in the
  game editor's Warnings tab, in a question before Play starts the game, and
  in the Run Log. Overrides that name the GPU the game is set to are not
  listed. A game you have not configured yet opens on the GPU the overrides
  name, or on the Steam interface's GPU when the interface is
  GPU-accelerated, so that Play starts it without a question. When the
  interface is GPU-accelerated and a game is set to another GPU, Play asks
  which GPU both should use. If the overrides would beat the game's GPU
  there as well, the question offers only the interface's GPU for the game,
  and says that the overrides have to change first for the other.
- **Two Steam clients share one library.** Each client takes every app in a
  library it scans for its own platform's.
  - *Linux Steam's tools.* The Windows client removes, or half-updates, the
    Proton builds and Steam Linux Runtimes it finds. So before each start of
    Windows Steam, WinSteam moves them (a rename on the same disk, nothing is
    copied) into a second library folder beside the Steam folder,
    `SteamLinuxTools`, which only Linux Steam is told about. Linux Steam
    lists it as a second library and uses and updates the tools there.
    `WINSTEAM_TOOLS_LIBRARY=off` in the config turns this off, and a folder
    path there chooses another place. A tool in a library on another disk
    cannot be moved this way and stays exposed; the start's output names it.
    `winsteam_tools_library.py status` shows what is where.
  - *Games.* When Linux Steam logs on it marks the games it would install
    differently "update required". One played in the last day or so it
    changes at once: it switches the game to its Linux build, or removes the
    files of a game it has no build for. Windows Steam downloads both again
    by itself at its next start. Until it has, the launcher shows a switched
    game as still having its Linux files, even where that build ships an
    `.exe`: Steam's own app cache says which platform each installed depot
    is for. The marks stay in the library for days; the launcher refuses a
    game for one only when a newer build is waiting. A game WinSteam has
    started has a Proton mapping in the Linux client (above), which keeps
    it from being switched or emptied.
- **In-game HDR output is unverified.** WinSteam switches desktop HDR on for
  the chosen monitor when a game starts and off when it exits, and that was
  measured. Whether a game then outputs HDR was not: the one game checked had
  its own HDR option off. The launcher no longer offers to add `DXVK_HDR=1`.

## Install

From the PKGBUILD:

```sh
git clone https://github.com/anishgoyal1108/winsteam
cd winsteam
makepkg -si
```

Or from a package attached to a release:

```sh
sudo pacman -U winsteam-<version>-any.pkg.tar.zst
```

Then run `winsteam`, or open **WinSteam** from your application menu, and the
setup wizard takes it from there: it installs the Proton build, builds the wine
prefix, installs the Windows Steam client, and connects your existing Steam
library so your installed games show up without downloading anything again.

Updating WinSteam itself: **Settings → Check for WinSteam updates** says when
a newer release is published. A package is then updated with `pacman -U`, and
a git checkout with `git pull`; WinSteam replaces its own files only when
they are neither (a release unpacked by hand), and keeps the previous ones
under `~/.local/state/winsteam/winsteam-previous-<date>`. A replacement that
fails or is interrupted puts them back by itself, and a top-level file the
previous release installed and the new one no longer has is removed and
named.

Proton builds: WinSteam offers only the builds that have been measured
against its patches. The list ships with it, and a newer one is read from
this repository so a build measured after a release shows up without a new
package: the updater asks at most once a day, in the background, and never
while Steam or a game is starting. `WINSTEAM_COMPAT_INDEX_URL=off` in
`~/.config/winsteam/config` turns that off, and
`winsteam-update index` shows where the list comes from and when it was last
asked. A fresh setup installs the newest build on the list. When the list
offers an older one as well, that one runs without the cross-GPU patch, which
is built for one release: its Steam interface is accelerated only on a GPU a
monitor is on, and rendered on the CPU otherwise. Moving a prefix to an older
build than it has run is not supported, and Settings says so before it does
it. A build that is still unpacked, or whose archive is still in the cache
and matches the published checksum, is not downloaded again.

Upgrading from 0.1.0: see [the 0.2.0 release notes](https://github.com/anishgoyal1108/winsteam/releases/tag/v0.2.0).

## Configuration

There is a lot of it. Per-game renderer, HDR output, GPU, GameMode, launch
arguments, pre-launch and post-launch hooks, and arbitrary environment
variables, all from the launcher. Global settings and every `WINSTEAM_*`
variable are in Settings.

## Development

New and edited modules carry parameter and return annotations on their
public functions.
