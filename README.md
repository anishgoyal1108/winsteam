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
released earlier this year. Big Picture mode works, and so does the in-game
overlay inside Big Picture.

It runs on the [Wineland fork of
proton-cachyos](https://github.com/nanomatters/proton-cachyos), plus some custom
DXVK modifications, wrapped in a setup process that does the whole thing for
you.

<p align="center">
  <img src="assets/wizard-welcome.png" width="820" alt="The setup wizard">
</p>

## Worth knowing

- Non-Wayland Steam support is not the focus and may not be as good.
- The overlay may not work in some 32-bit games.

Everything else should just work.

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

## Configuration

There is a lot of it. Per-game renderer, HDR output, GPU, GameMode, launch
arguments, pre-launch and post-launch hooks, and arbitrary environment
variables, all from the launcher. Global settings and every `WINSTEAM_*`
variable are in Settings.

## Development

New and edited modules carry parameter and return annotations on their
public functions.
