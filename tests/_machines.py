"""A machine other than the one the suite runs on, as a directory.

WinSteam reads the hardware and the desktop from a handful of places: the
DRM tree for cards and connectors, a compositor's own command for the outputs
it drives, Flatpak's override files, the configured build's files, and the
CPU's flag list. Every one of them can be pointed somewhere else, so a
`Machine` lays those places out under a temporary directory and runs the
real scripts and command lines against them.

Nothing here is mocked inside WinSteam: the shell resolver starts the real
GPU command line, which reads the tree. What is simulated is the machine.

The seams, all of them environment variables or files:

    WINSTEAM_SYS_DRM              cards and connectors (winsteam/gpu.py,
                                  winsteam/ui/display.py)
    WINSTEAM_VULKAN_ICD_DIRS      where Vulkan driver manifests are
    WINSTEAM_NVIDIA_VERSION_FILE  the NVIDIA kernel module's version file
    WINSTEAM_CPUINFO              the CPU flags (winsteam-update.sh)
    WINSTEAM_SYS_HID              HID devices (winsteam/hid.py)
    WINSTEAM_MODULES_ALIAS        which products a kernel driver binds
    FLATPAK_SYSTEM_DIR, HOME      Flatpak's override files
    PATH                          which compositor tools exist, and what
                                  they answer
    XDG_CURRENT_DESKTOP, SWAYSOCK, HYPRLAND_INSTANCE_SIGNATURE
                                  which desktop is running
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAYLOAD = ROOT / "patches" / "data" / "wine-cross-gpu-cef"
FLATPAK_APP = "com.valvesoftware.Steam"

# What upstream compiled into a winewayland that identifies the compositor
# GPU by itself; patches/30-wine-cross-gpu-cef.sh looks for these bytes.
NATIVE_MARKER = b"compositor main device PCI identity unavailable"

# What patches/10-proton-native-steam.sh leaves in a proton script.
PATCHED_PROTON = (
    '#!/usr/bin/env python3\n'
    'log("PROTON_NATIVE_STEAM: bypassing builtin steam.exe stub")\n')

# The host commands the scripts under test need. The compositor tools are
# deliberately not among them: a machine has the ones its fixture gives it,
# whatever is installed on the machine running the suite.
HOST_TOOLS = (
    "sh", "python3", "awk", "sed", "grep", "head", "tail", "tr", "cut", "ls",
    "wc", "cat", "dirname", "basename", "sort", "cmp", "env", "mkdir", "rm",
    "mv", "cp", "date", "id", "uname", "readlink", "find", "sha256sum",
    "stat", "touch", "true", "false", "test", "expr", "sleep", "pgrep", "ps",
    "od", "dd", "tar", "curl", "printf", "tee",
)

# A CTA-861 extension block whose HDR static metadata block lists the PQ
# transfer function, after a base block: what an HDR monitor's EDID carries.
EDID_SDR = bytes(128)
EDID_HDR = bytes(128) + bytes(
    [0x02, 0x03, 0x08, 0x00, (7 << 5) | 3, 0x06, 0x05, 0x00]) + bytes(120)

CPU_FLAGS_V3 = "fpu sse sse2 ssse3 sse4_1 sse4_2 avx avx2 bmi1 bmi2 fma movbe"
CPU_FLAGS_V1 = "fpu sse sse2 ssse3 sse4_1 sse4_2 avx"


class Machine:
    """One simulated machine. Describe it, then ask it things."""

    def __init__(self, base):
        self.base = Path(base)
        self.home = self.base / "home"
        self.drm = self.base / "sys" / "class" / "drm"
        self.devices = self.base / "sys" / "devices" / "pci0000:00"
        self.bin = self.base / "bin"
        self.icd = self.base / "vulkan" / "icd.d"
        self.calls = self.base / "compositor-calls"
        self.session = {}
        self.config = {}
        self.steam = None
        self.tool = None
        for directory in (self.home, self.drm, self.devices, self.bin,
                          self.icd, self.base / "flatpak-system",
                          self.base / "sys" / "hid"):
            directory.mkdir(parents=True)
        for name in HOST_TOOLS:
            found = shutil.which(name)
            if found:
                (self.bin / name).symlink_to(found)
        self.cpu(CPU_FLAGS_V3)

    # -- hardware ------------------------------------------------------------
    def gpu(self, card, vendor, device, slot, driver, boot=False):
        """A graphics card: vendor and device are PCI ids without 0x."""
        pci = self.devices / slot
        pci.mkdir()
        (pci / "vendor").write_text(f"0x{vendor}\n")
        (pci / "device").write_text(f"0x{device}\n")
        (pci / "boot_vga").write_text("1\n" if boot else "0\n")
        drivers = self.base / "sys" / "bus" / "pci" / "drivers" / driver
        drivers.mkdir(parents=True, exist_ok=True)
        (pci / "driver").symlink_to(drivers)
        node = self.drm / card
        node.mkdir()
        (node / "device").symlink_to(pci)
        return slot

    def connector(self, card, name, connected=True, hdr=False):
        """A connector on a card, with a monitor on it or not."""
        node = self.drm / f"{card}-{name}"
        node.mkdir()
        (node / "status").write_text(
            "connected\n" if connected else "disconnected\n")
        if connected:
            (node / "edid").write_bytes(EDID_HDR if hdr else EDID_SDR)
        return name

    def controller(self, vendor, product, name, driver=None, interfaces=1):
        """A HID device with `interfaces` entries, each bound to `driver`."""
        for number in range(interfaces):
            node = (self.base / "sys" / "hid" /
                    f"0003:{vendor}:{product}.{number + 1:04X}".upper())
            suffix = 0
            while node.exists():
                suffix += 1
                node = node.with_name(f"{node.name[:-4]}{0x100 + suffix:04X}")
            node.mkdir()
            (node / "uevent").write_text(
                f"HID_ID=0003:0000{vendor}:0000{product}\n".upper()
                + f"HID_NAME={name}\n")
            if driver:
                (node / "driver").symlink_to(
                    f"../../../../bus/hid/drivers/{driver}")

    def driver_table(self, module, *products):
        """The kernel's module table: `module` binds each (vendor, product)."""
        with (self.base / "modules.alias").open("a") as table:
            for vendor, product in products:
                table.write(f"alias hid:b0003g*v0000{vendor.upper()}"
                            f"p0000{product.upper()} {module}\n")

    def nvidia_driver(self, version="610.57.04"):
        """The NVIDIA driver is installed: its Vulkan manifest and the
        kernel module's version file exist."""
        (self.icd / "nvidia_icd.json").write_text("{}\n")
        (self.base / "nvidia-version").write_text(
            f"NVRM version: NVIDIA UNIX Open Kernel Module for x86_64  "
            f"{version}  Release Build\n")

    def cpu(self, flags):
        (self.base / "cpuinfo").write_text(
            f"processor\t: 0\nflags\t\t: {flags}\n")

    # -- desktop -------------------------------------------------------------
    def _tool(self, name, script):
        path = self.bin / name
        path.write_text("#!/bin/sh\n" + script)
        path.chmod(0o755)

    def kde(self, outputs):
        """Plasma, answering kscreen-doctor for these output names."""
        self.session = {"XDG_CURRENT_DESKTOP": "KDE"}
        state = self.base / "kscreen.json"
        state.write_text(json.dumps({"outputs": [
            {"name": name, "hdr": False, "wcg": False} for name in outputs]}))
        self._tool("kscreen-doctor",
                   f'if [ "$1" = -j ]; then cat "{state}"; exit 0; fi\n'
                   f'echo "kscreen-doctor $*" >> "{self.calls}"\n')

    def sway(self, outputs):
        self.session = {"XDG_CURRENT_DESKTOP": "sway",
                        "SWAYSOCK": str(self.base / "sway.sock")}
        state = self.base / "sway.json"
        state.write_text(json.dumps(
            [{"name": name, "hdr": False} for name in outputs]))
        self._tool("swaymsg",
                   f'if [ "$1" = -t ]; then cat "{state}"; exit 0; fi\n'
                   f'echo "swaymsg $*" >> "{self.calls}"\n')

    def hyprland(self, outputs):
        self.session = {"XDG_CURRENT_DESKTOP": "Hyprland",
                        "HYPRLAND_INSTANCE_SIGNATURE": "fixture"}
        state = self.base / "hypr.json"
        state.write_text(json.dumps(
            [{"name": name, "currentFormat": "XRGB8888"} for name in outputs]))
        self._tool("hyprctl",
                   f'if [ "$1" = -j ]; then cat "{state}"; exit 0; fi\n'
                   f'echo "hyprctl $*" >> "{self.calls}"\n')

    def gnome(self):
        """GNOME: there is nothing to ask which outputs are driven."""
        self.session = {"XDG_CURRENT_DESKTOP": "GNOME"}

    def no_desktop_tools(self, name="XFCE"):
        """A desktop WinSteam has no backend for."""
        self.session = {"XDG_CURRENT_DESKTOP": name}

    def compositor_calls(self):
        try:
            return self.calls.read_text().splitlines()
        except OSError:
            return []

    # -- Steam ---------------------------------------------------------------
    def steam_flatpak(self, overrides=None):
        """Steam is the Flatpak, with these [Environment] overrides."""
        self.steam = (self.home / ".var" / "app" / FLATPAK_APP / ".local"
                      / "share" / "Steam")
        (self.steam / "steamapps").mkdir(parents=True)
        self.flatpak_overrides(overrides or {})
        return self.steam

    def steam_native(self):
        self.steam = self.home / ".local" / "share" / "Steam"
        (self.steam / "steamapps").mkdir(parents=True)
        return self.steam

    def flatpak_overrides(self, assigned):
        """The user's override file for Steam, as Flatseal would leave it."""
        path = (self.home / ".local" / "share" / "flatpak" / "overrides"
                / FLATPAK_APP)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("[Environment]\n" + "".join(
            f"{key}={value}\n" for key, value in assigned.items()))

    def build(self, name="some-build", *, native=True, payload=False,
              runtime_appid=None):
        """The configured Proton build.

        native: its own winewayland identifies the compositor GPU, so it can
        show an interface rendered on any GPU. payload: WinSteam's cross-GPU
        libraries are installed in it.
        """
        self.tool = self.steam / "compatibilitytools.d" / name
        unix = self.tool / "files" / "lib" / "wine" / "x86_64-unix"
        unix.mkdir(parents=True)
        (self.tool / "proton").write_text(PATCHED_PROTON)
        (self.tool / "version").write_text(f"1700000000 {name}\n")
        if runtime_appid is not None:
            (self.tool / "toolmanifest.vdf").write_text(
                '"manifest"\n{\n  "commandline" "/proton %verb%"\n'
                f'  "require_tool_appid" "{runtime_appid}"\n}}\n')
        for library in ("win32u.so", "winewayland.so"):
            if payload:
                # The same bytes without the copy: installed means equal.
                (unix / library).symlink_to(PAYLOAD / library)
            else:
                marker = (NATIVE_MARKER if native and
                          library == "winewayland.so" else b"")
                (unix / library).write_bytes(b"\x7fELF stock " + marker + b"\0")
        self.config["WINSTEAM_TOOL"] = name
        return self.tool

    def configure(self, **settings):
        """Lines of the user's ~/.config/winsteam/config."""
        self.config.update(settings)

    # -- asking --------------------------------------------------------------
    def environment(self, **extra):
        config = self.base / "winsteam-config"
        config.write_text("".join(
            f"{key}={value}\n" for key, value in self.config.items()))
        environment = {
            "PATH": str(self.bin),
            "HOME": str(self.home),
            "LANG": "C.UTF-8",
            "QT_QPA_PLATFORM": "offscreen",
            "PYTHONDONTWRITEBYTECODE": "1",
            "WINSTEAM_HOME": str(ROOT),
            "WINSTEAM_CONFIG": str(config),
            "WINSTEAM_STATE": str(self.base / "state"),
            "WINSTEAM_CACHE": str(self.base / "cache"),
            "WINSTEAM_SYS_DRM": str(self.drm),
            "WINSTEAM_SYS_HID": str(self.base / "sys" / "hid"),
            "WINSTEAM_MODULES_ALIAS": str(self.base / "modules.alias"),
            "WINSTEAM_VULKAN_ICD_DIRS": str(self.icd),
            "WINSTEAM_NVIDIA_VERSION_FILE": str(self.base / "nvidia-version"),
            "WINSTEAM_CPUINFO": str(self.base / "cpuinfo"),
            "FLATPAK_SYSTEM_DIR": str(self.base / "flatpak-system"),
        }
        environment.update(self.session)
        environment.update(extra)
        return environment

    def run(self, *command, **extra):
        return subprocess.run(
            list(command), capture_output=True, text=True, timeout=60,
            cwd=self.base, env=self.environment(**extra))

    def script(self, name, *args, **extra):
        return self.run("sh", str(ROOT / name), *args, **extra)

    def python(self, name, *args, **extra):
        return self.run("python3", "-B", str(ROOT / name), *args, **extra)

    def interface(self, **extra):
        """How the Steam interface would be drawn: winsteam-cef.sh's own
        report, as {mode, args, gpu, decision, flag, env}."""
        result = self.script("winsteam-cef.sh", **extra)
        report = {"stderr": result.stderr, "rc": result.returncode}
        for line in result.stdout.splitlines():
            key, _, value = line.partition(":")
            report[key.strip()] = value.strip()
        return report

    def settings_state(self, selector):
        """What the Settings dialog is told about accelerating the interface
        on this GPU: (acceleration can take effect, how the GPU relates to
        the display). The Python half of what interface() resolves."""
        result = self.run(
            "python3", "-B", "-c",
            "import sys; sys.path.insert(0, sys.argv[1])\n"
            "from winsteam import compat\n"
            "print(int(compat.cef_gpu_usable()))\n"
            "print(compat.cef_cross_gpu_state(sys.argv[2]))\n",
            str(ROOT), selector)
        lines = result.stdout.splitlines() + ["", ""]
        return lines[0] == "1", lines[1]

    def play(self, card=None):
        """What the launcher does with a game nobody has configured, by its
        own methods on a stand-in window: (the card the game opens on, the
        (category, variable) pairs the environment check raises at Play).
        With `card`, the check is for a game moved to that card."""
        result = self.run(
            "python3", "-B", "-c",
            "import sys; sys.path.insert(0, sys.argv[1])\n"
            "from types import MethodType, SimpleNamespace\n"
            "import winsteam_launcher as launcher\n"
            "class Box:\n"
            "    def __init__(self, data): self.data = data\n"
            "    def currentData(self): return self.data\n"
            "window = SimpleNamespace(\n"
            "    _offered_gpu=None, _default_gpu='', _sandbox=None,\n"
            "    _layers=frozenset(), current='', _auto_renderer='dxvk',\n"
            "    renderer=Box('dxvk'), _game_environment_entries=list,\n"
            "    _game_environment_syntax_issues=list)\n"
            "for name in ('_game_gpu_default', '_game_gpu_profile',\n"
            "             '_game_gpu_vendor', '_sandbox_environment',\n"
            "             '_installed_layers', '_environment_entries',\n"
            "             'environment_issues'):\n"
            "    setattr(window, name,\n"
            "            MethodType(getattr(launcher.Launcher, name), window))\n"
            "offered = window._game_gpu_default()\n"
            "window.gpu = Box(sys.argv[2] or offered)\n"
            "print(offered)\n"
            "for issue in window.environment_issues():\n"
            "    print(issue.category + '\\t' + issue.entry.key)\n",
            str(ROOT), card or "")
        assert result.returncode == 0, result.stderr
        lines = result.stdout.splitlines()
        return lines[0], [tuple(line.split("\t")) for line in lines[1:]]

    def gpu_env(self, selector):
        """The environment a game set to this GPU is given."""
        result = self.python("winsteam_gpu.py", "env", selector)
        return dict(pair.split("=", 1) for pair in result.stdout.split())

    def gpu_rc(self, *args):
        return self.python("winsteam_gpu.py", *args).returncode

    def gpu_rows(self):
        """(card, vendor, pci id, driver, slot) for each listed GPU."""
        rows = []
        for line in self.python("winsteam_gpu.py", "list").stdout.splitlines():
            parts = line.split()
            if len(parts) >= 6 and parts[0].startswith("["):
                rows.append((parts[1], parts[2], parts[3],
                             parts[4].removeprefix("driver="),
                             parts[5].removeprefix("slot=")))
        return rows

    def hdr_status(self):
        """(backend, {output: hdr-capable}) for the connected outputs."""
        lines = self.python("winsteam_hdr.py", "status").stdout.splitlines()
        backend = lines[0].split(":", 1)[1].strip() if lines else ""
        capable = {}
        for line in lines[1:]:
            parts = line.split()
            if len(parts) >= 3 and parts[1] == "connected":
                capable[parts[0]] = parts[2] == "hdr-capable=yes"
        return backend, capable

    def hdr_offer(self):
        """The outputs the launcher offers an HDR switch for: connected,
        HDR in the EDID, and part of the desktop where that can be told."""
        offered = []
        for line in self.python("winsteam_hdr.py", "status").stdout.splitlines()[1:]:
            parts = line.split()
            if (len(parts) >= 3 and parts[1] == "connected"
                    and parts[2] == "hdr-capable=yes"
                    and "not used by the desktop" not in line):
                offered.append(parts[0])
        return sorted(offered)

    def hdr_enable(self, output):
        return self.python("winsteam_hdr.py", "enable", output)

    def variant(self, **extra):
        """The build variant the updater would download for this CPU."""
        for line in self.script("winsteam-update.sh", "check",
                                **extra).stdout.splitlines():
            if line.strip().startswith("variant:"):
                return line.split(":", 1)[1].strip()
        return ""

    def raw_hid(self, **extra):
        """What a session would pass to Windows as raw HID, resolved the way
        the session script does it: through winsteam-env.sh, then
        winsteam_hid.py raw-list. (value, reason)."""
        lines = self.shell(
            'python3 -B "$WINSTEAM_HOME/winsteam_hid.py" raw-list',
            **extra).split("\n")
        return lines[0], (lines[1] if len(lines) > 1 else "")

    def shell(self, text, **extra):
        return self.run("sh", "-c", f'. "{ROOT / "winsteam-env.sh"}"; {text}',
                        **extra).stdout
