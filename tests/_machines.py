"""A simulated machine laid out as a directory that the real scripts run against."""

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAYLOAD = ROOT / "patches" / "data" / "wine-cross-gpu-cef"
FLATPAK_APP = "com.valvesoftware.Steam"

# Bytes of a winewayland that identifies the compositor GPU by itself.
NATIVE_MARKER = b"compositor main device PCI identity unavailable"

# What patches/10-proton-native-steam.sh leaves in a proton script.
PATCHED_PROTON = (
    '#!/usr/bin/env python3\n'
    'log("PROTON_NATIVE_STEAM: bypassing builtin steam.exe stub")\n')

# Host commands the scripts need; compositor tools come only from a machine's fixture.
HOST_TOOLS = (
    "sh", "python3", "awk", "sed", "grep", "head", "tail", "tr", "cut", "ls",
    "wc", "cat", "dirname", "basename", "sort", "cmp", "env", "mkdir", "rm",
    "mv", "cp", "date", "id", "uname", "readlink", "find", "sha256sum",
    "stat", "touch", "true", "false", "test", "expr", "sleep", "pgrep", "ps",
    "od", "dd", "tar", "curl", "printf", "tee",
)

# An HDR monitor's EDID: a CTA-861 block whose HDR static metadata lists PQ.
EDID_SDR = bytes(128)
EDID_HDR = bytes(128) + bytes(
    [0x02, 0x03, 0x08, 0x00, (7 << 5) | 3, 0x06, 0x05, 0x00]) + bytes(120)

CPU_FLAGS_V3 = "fpu sse sse2 ssse3 sse4_1 sse4_2 avx avx2 bmi1 bmi2 fma movbe"
CPU_FLAGS_V1 = "fpu sse sse2 ssse3 sse4_1 sse4_2 avx"


def put_on_path(program, link):
    """Link a program into a folder; one of a Python environment is run by its own path instead."""
    program, link = Path(program), Path(link)
    if (program.parent.parent / "pyvenv.cfg").is_file():
        # Started through a link in another folder, such an interpreter is the one it was made from.
        link.write_text(f'#!/bin/sh\nexec {shlex.quote(str(program))} "$@"\n')
        link.chmod(0o755)
    else:
        link.symlink_to(program)


def python_environment(base):
    """A Python environment made by hand in base: its python3 is a link to this interpreter's own."""
    real = Path(getattr(sys, "_base_executable", None) or sys.executable).resolve()
    (Path(base) / "bin").mkdir(parents=True)
    (Path(base) / "bin" / "python3").symlink_to(real)
    (Path(base) / "pyvenv.cfg").write_text(f"home = {real.parent}\n")
    return Path(base)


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
                put_on_path(found, self.bin / name)
        self.cpu(CPU_FLAGS_V3)

    # Hardware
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

    def nvidia_driver(self, version="610.57.04", per_architecture=False):
        """The NVIDIA driver is installed: its manifest, or one per architecture, and its version."""
        if per_architecture:
            for vendor, library in (("nvidia", "libGLX_nvidia.so.0"),
                                    ("radeon", "libvulkan_radeon.so")):
                for arch, folder in (("i686", "lib"), ("x86_64", "lib64")):
                    (self.icd / f"{vendor}_icd.{arch}.json").write_text(
                        '{"ICD": {"library_path": "/usr/%s/%s"}}\n' % (folder, library))
        else:
            (self.icd / "nvidia_icd.json").write_text("{}\n")
        (self.base / "nvidia-version").write_text(
            f"NVRM version: NVIDIA UNIX Open Kernel Module for x86_64  "
            f"{version}  Release Build\n")

    def cpu(self, flags):
        (self.base / "cpuinfo").write_text(
            f"processor\t: 0\nflags\t\t: {flags}\n")

    # Desktop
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

    # Steam
    def steam_flatpak(self, overrides=None):
        """Steam is the Flatpak, with these [Environment] overrides."""
        self.steam = (self.home / ".var" / "app" / FLATPAK_APP / ".local"
                      / "share" / "Steam")
        (self.steam / "steamapps").mkdir(parents=True)
        # The folder Flatpak keeps for an installed app, and a command of that name.
        (self.home / ".local" / "share" / "flatpak" / "app" / FLATPAK_APP
         / "current").mkdir(parents=True)
        if not (self.bin / "flatpak").exists():
            self._tool("flatpak", "exit 0\n")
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
        """The configured Proton build: native winewayland or not, cross-GPU payload or not."""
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

    # Asking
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
        """winsteam-cef.sh's report on the interface: {mode, args, gpu, decision, flag, env}."""
        result = self.script("winsteam-cef.sh", **extra)
        report = {"stderr": result.stderr, "rc": result.returncode}
        for line in result.stdout.splitlines():
            key, _, value = line.partition(":")
            report[key.strip()] = value.strip()
        return report

    def settings_state(self, selector):
        """What Settings is told about accelerating the interface on this GPU."""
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
        """The card an unconfigured game opens on and what the environment check raises at Play."""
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

    def gpu_env(self, selector, machine=None):
        """The environment a game set to this GPU is given, here or on a named architecture."""
        if machine is None:
            result = self.python("winsteam_gpu.py", "env", selector)
        else:
            result = self.run(
                "python3", "-B", "-c",
                "import sys; sys.path.insert(0, sys.argv[1])\n"
                "from unittest.mock import patch\n"
                "from winsteam import gpu\n"
                "with patch.object(gpu, '_machine', return_value=sys.argv[2]):\n"
                "    raise SystemExit(gpu.main(['winsteam-gpu', 'env', sys.argv[3]]))\n",
                str(ROOT), machine, selector)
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
        """The outputs the launcher offers an HDR switch for."""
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
        """What a session would pass to Windows as raw HID: (value, reason)."""
        lines = self.shell(
            'python3 -B "$WINSTEAM_HOME/winsteam_hid.py" raw-list',
            **extra).split("\n")
        return lines[0], (lines[1] if len(lines) > 1 else "")

    def shell(self, text, **extra):
        return self.run("sh", "-c", f'. "{ROOT / "winsteam-env.sh"}"; {text}',
                        **extra).stdout
