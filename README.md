<p align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="assets/logo-dark.svg"><img src="assets/logo-light.svg" width="440" alt="WinSteam"></picture></p>

WinSteam runs the **Windows** Steam client on Linux, natively on Wayland, with the Steam overlay and Steam Input working. A native Wayland session has less input delay and more frames than XWayland, and until now it cost you both. Big Picture works too, with the overlay inside it.

It is also one launcher for the Wine compatibility layers and tools a game needs. Each game gets its own renderer (DXVK, vkd3d-proton, D7VK, dxwrapper, native Vulkan or OpenGL), GPU, HDR monitor, GameMode, MangoHud, vkBasalt, vkSumi, upscaler and low-latency switches, launch arguments and hooks, all checked against the [proton-salkim](https://github.com/nanomatters/proton-salkim) build and the Steam Linux Runtime it runs on.

[![WinSteam: A Better Way to Run Games on Wayland?](https://img.youtube.com/vi/bI54wG2o8D8/maxresdefault.jpg)](https://www.youtube.com/watch?v=bI54wG2o8D8)
<p align="center"><img src="assets/launcher.png" width="900" alt="The WinSteam launcher"><br><img src="assets/wizard-welcome.png" width="820" alt="The setup wizard"></p>

## What you get
- **A setup wizard.** It downloads a measured proton-salkim build, patches it, creates the prefix, installs Windows Steam and adopts your library without a new download.
- **Steam Input per game.** Each game runs under its real AppID, so its controller layout applies. A Steam Controller reaches Windows Steam with nothing to tick.
- **The overlay in every renderer**, DirectDraw and Direct3D 3 to 7 games included (through D7VK).
- **HDR.** A launch turns desktop HDR on for the ticked monitor, opens the game there, tells the game HDR is on, and turns it off at exit.
- **Migration.** Launch options, saves, controller layouts and non-Steam games come across from Linux Steam.

## Install
Take one file from the [latest release](https://github.com/anishgoyal1108/winsteam/releases/latest) and check it: `sha256sum -c --ignore-missing SHA256SUMS`.

| System | Install |
|---|---|
| Any distribution, Bazzite and other image-based ones included; no root | `tar -xf winsteam-0.3.0.tar.gz && sh winsteam-0.3.0/install.sh` |
| The same, from one file with its own Python | `chmod +x WinSteam-0.3.0-x86_64.AppImage`, then open it |
| Fedora | `sudo dnf install ./winsteam-0.3.0-1.x86_64.rpm` |
| Debian, Ubuntu | `sudo apt install ./winsteam_0.3.0-1_amd64.deb` |
| Arch | `sudo pacman -U ./winsteam-0.3.0-1-x86_64.pkg.tar.zst`, or from source: `git clone https://github.com/anishgoyal1108/winsteam && cd winsteam && makepkg -si` |

- Run `winsteam`, or open **WinSteam** from the application menu. The wizard does the rest.
- It needs a Wayland desktop session (not Steam's Game Mode) and Steam for Linux (Flatpak or native) started once; that Steam need not be signed in. HDR switching supports KDE Plasma, Hyprland and Sway; on GNOME, turn HDR on in Settings > Displays before a launch.
- Nothing has to be configured. Per-game settings are in the launcher; global ones are in Settings and in `~/.config/winsteam/config`.
- **Installer:** WinSteam goes to `~/.local/lib/winsteam`, its commands to `~/.local/bin`. `--prefix DIR` picks another place, `--uninstall` removes it. Where the system Python lacks PyQt6 it downloads a Python environment of its own.
- **AppImage:** opening it installs the same copy with the Python it carries, then starts the launcher. A file manager asks before it runs the file: choose Launch. It needs FUSE 2 or 3 (with neither, add `--appimage-extract-and-run`). `./WinSteam-0.3.0-x86_64.AppImage --uninstall` removes the copy.
- **Updates:** an installer or AppImage copy updates with `sh ~/.local/lib/winsteam/winsteam-selfupdate.sh install`. A package is updated by installing the new file; the update check names the command.
- **`steam://` links** stay with the Steam that had them: a package takes none until setup has asked, and setup hands them to WinSteam only when "Open steam:// links with WinSteam" is ticked in the wizard (`--mime` for `winsteam-setup`).
- **After a package is removed**, the menu entries setup wrote stay in `~/.local/share/applications` as hidden files (`winsteam-launcher.desktop`, `winsteam-url-handler.desktop`, `winsteam-<appid>.desktop`). Menus leave them out; delete them at will.
- `winsteam-run-in-prefix.sh` is a script in the install folder (`/usr/lib/winsteam` or `~/.local/lib/winsteam`), not a command on `PATH`.
- **Not tested:** SteamOS and NixOS. Tested only in containers: openSUSE and Debian. GNOME was tested in one Wayland session, Snap Steam by unit tests only.

## Updated in version 0.2.0
- The base is proton-salkim (formerly Wineland). Only builds measured against WinSteam's patches are offered, and the list updates without a new WinSteam release.
- Steam Input needs no setting: a controller the kernel's `hid-steam` driver handles is passed to Windows Steam, one plugged in after Steam started included.
- The Steam interface can render on a GPU, Big Picture included, and across two GPUs with a 120 frames a second limit. CPU rendering stays the default.
- A launch with a monitor ticked for HDR sets `DXVK_HDR=1` itself and leaves HDR you switched on by hand alone.
- A game opens on the desktop's primary monitor (Plasma, GNOME), or on the monitor ticked for HDR.
- The DXVK patch is gone: DXVK 3.1 builds its DXGI entry points hot-patchable, a change contributed from this project. Three patch modules remain, one optional.
- Two Steam clients share one library safely: Linux Steam's Proton builds and runtimes move to a library Windows Steam does not scan, WinSteam keeps its own Steam Linux Runtime, and each game it starts gets a Proton mapping in Linux Steam.
- Play asks once before a launch that may not work: settings the renderer ignores, a GPU pinned by Steam's Flatpak overrides, variables the overrides remove, a monitor without HDR.
- Closing the launcher leaves Steam and the game running. A launcher opened during a launch shows that game and its log.
- Launch arguments go into Steam's launch options and are taken back when you empty them.
- "Recently played" and "Release date" list the newest game first.
- Settings can back up, restore and reset WinSteam's data. An unreadable library list, games file or renderer profile stops a save and loses nothing.
- WinSteam checks for its own releases and replaces its files only when they are neither a package nor a git checkout.
- The scripts name what is missing ("no Steam installation was found", "no Proton build is installed") and print short usage texts.
- The package is built for `x86_64` and lists every program it calls as a dependency.

## Known issues
- Steam Input is automatic only for controllers the kernel's `hid-steam` driver handles. Tick any other under Settings, "Controllers (raw HID)". Bluetooth was not tested.
- Update a Steam Controller's firmware from Linux Steam. Windows Steam under Wine cannot reach the controller's bootloader.
- Linux Steam switches or empties Windows games in a shared library when it logs on. A game WinSteam has started is protected; "Verify integrity of game files" repairs any other.
- Steam's Flatpak GPU overrides beat a game's GPU choice. The launcher warns and names the override.
- An accelerated Steam interface on a GPU no monitor is connected to adds load on the GPU your monitors use while the Steam window animates.
- An HDR10 picture rarely comes up as SDR (2 of 34 test runs); the cause is not known.
- The launcher lists the games of the account that last signed in to Windows Steam.
- The overlay may not work in some 32-bit games, and X11 sessions are not the focus.

[`patches/README.md`](patches/README.md) describes the patch modules and the build list.
