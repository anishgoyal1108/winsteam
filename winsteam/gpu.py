"""GPU enumeration and render-device selection, without assuming one machine's hardware."""
import json
import os
import re
import shlex
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

from winsteam import flatpak, perms
from winsteam.env import env

DRM = Path("/sys/class/drm")
VULKAN_ICD_DIRS = ("/usr/share/vulkan/icd.d", "/etc/vulkan/icd.d",
                   "/usr/local/share/vulkan/icd.d")


def drm_root() -> Path:
    """Where the DRM cards and connectors are listed; WINSTEAM_SYS_DRM overrides it."""
    override = os.environ.get("WINSTEAM_SYS_DRM")
    return Path(override) if override else DRM


def vulkan_icd_dirs() -> tuple[str, ...]:
    """Where Vulkan driver manifests are looked for; WINSTEAM_VULKAN_ICD_DIRS overrides it."""
    override = os.environ.get("WINSTEAM_VULKAN_ICD_DIRS")
    if override:
        return tuple(part for part in override.split(":") if part)
    return VULKAN_ICD_DIRS


# PCI vendor ids to a name a selector can use; an unlisted vendor goes by its hex id.
VENDORS = {
    "0x1002": "amd",
    "0x1022": "amd",
    "0x10de": "nvidia",
    "0x8086": "intel",
}


@dataclass(frozen=True)
class Gpu:
    """One render-capable device, as read from sysfs."""

    card: str
    vendor: str
    pci_id: str = ""
    pci_slot: str = ""
    boot_vga: bool = False
    driver: str = ""


def _read(p: Path, default: str = "") -> str:
    try:
        return p.read_text().strip()
    except OSError:
        return default


def gpus() -> list[Gpu]:
    """Every render-capable GPU, in kernel card order, read from sysfs."""
    out: list[Gpu] = []
    try:
        cards = sorted(drm_root().glob("card[0-9]*"),
                       key=lambda p: int(re.sub(r"\D", "", p.name) or 0))
    except OSError:
        return out
    for card in cards:
        if "-" in card.name:            # a connector, not a card
            continue
        dev = card / "device"
        vendor = _read(dev / "vendor")
        device = _read(dev / "device")
        if not vendor:
            continue
        pci = ""
        try:
            pci = os.path.basename(os.path.realpath(dev))
        except OSError:
            pass  # no pci slot resolved; the card is still listed without one
        vend = VENDORS.get(vendor.lower(), vendor.lower().replace("0x", ""))
        # boot_vga marks the GPU the firmware booted on, which is not the same as integrated.
        out.append(Gpu(
            card=card.name,
            vendor=vend,
            pci_id=f"{vendor[2:]}:{device[2:]}" if device else vendor[2:],
            pci_slot=pci,
            boot_vga=_read(dev / "boot_vga") == "1",
            driver=os.path.basename(
                os.path.realpath(dev / "driver")) if (dev / "driver").exists() else "",
        ))
    return out


def display_gpu() -> Gpu | None:
    """The GPU that owns a connected connector: the default, as it avoids a cross-GPU copy."""
    try:
        for conn in sorted(drm_root().glob("card[0-9]*-*")):
            if _read(conn / "status") != "connected":
                continue
            card = conn.name.split("-", 1)[0]
            for g in gpus():
                if g.card == card:
                    return g
    except OSError:
        pass  # an unreadable DRM tree falls back to the first enumerated GPU
    rows = gpus()
    return rows[0] if rows else None


def compositor_gpus() -> list[Gpu]:
    """The cards behind the outputs the running compositor drives; empty when it cannot be asked."""
    # Imported here: winsteam/display.py imports drm_root from this module at its top.
    from winsteam import display

    try:
        live = display.desktop_outputs(display.outputs()) or set()
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        # No compositor to ask, or an answer of the wrong shape, means no compositor.
        return []
    cards = set()
    try:
        for name in sorted(live):
            for conn in drm_root().glob(f"card[0-9]*-{name}"):
                if _read(conn / "status") == "connected":
                    cards.add(conn.name.split("-", 1)[0])
    except OSError:
        return []
    return [g for g in gpus() if g.card in cards]


def drives_display(selector: str | int | None) -> bool | None:
    """Whether the selected GPU is one the desktop is shown on; None when that cannot be told."""
    selected = resolve(selector)
    if selected is None:
        return None
    shown = compositor_gpus()
    if not shown:
        cards = set()
        try:
            for conn in drm_root().glob("card[0-9]*-*"):
                if _read(conn / "status") == "connected":
                    cards.add(conn.name.split("-", 1)[0])
        except OSError:
            return None
        if len(cards) != 1:
            return None
        shown = [g for g in gpus() if g.card in cards]
    if not shown:
        return None
    return any(device_key(g) == device_key(selected) for g in shown)


def describe() -> str:
    rows = gpus()
    if not rows:
        return f"no GPUs found in {drm_root()}"
    lines = []
    for i, g in enumerate(rows):
        lines.append(f"  [{i}] {g.card:<7} {g.vendor:<7} {g.pci_id:<10} "
                     f"driver={g.driver or '-':<10} slot={g.pci_slot}"
                     f"{'  boot' if g.boot_vga else ''}")
    return "\n".join(lines)


def resolve(selector: str | int | None) -> Gpu | None:
    """Map a selector (vendor, index, PCI id, card name) onto a GPU; None for "auto" and ""."""
    if selector is None or selector == "" or selector in ("auto", "default"):
        return None
    rows = gpus()
    sel = str(selector).strip().lower()
    # isdecimal, not isdigit: int() rejects superscripts, and the selector is edited by hand.
    if sel.isdecimal() and int(sel) < len(rows):
        return rows[int(sel)]
    for g in rows:
        if sel in (g.card, g.pci_id, g.pci_slot):
            return g
    # A vendor with several cards: prefer the one that drives the display.
    same = [g for g in rows if g.vendor == sel]
    if same:
        disp = display_gpu()
        if disp:
            for g in same:
                if g.card == disp.card:
                    return g
        return same[0]
    return None


def device_key(device: Gpu | None) -> str:
    """Stable identity for comparisons between two accepted selectors."""
    if not device:
        return ""
    return device.pci_slot or device.card or device.pci_id


def same_device(first, second) -> bool:
    """Whether two selectors resolve to the same physical GPU."""
    first_key = device_key(resolve(first))
    second_key = device_key(resolve(second))
    return bool(first_key) and first_key == second_key


def device_label(device: Gpu | None) -> str:
    """Short user-facing name for a GPU record."""
    if not device:
        return "unknown GPU"
    vendor = (device.vendor or "GPU").upper()
    card = device.card
    pci_id = device.pci_id
    details = ", ".join(value for value in (card, pci_id) if value)
    return f"{vendor} ({details})" if details else vendor


# The architecture a driver manifest's file name can carry, and other spellings of the same one.
_ICD_NAME_ARCH = re.compile(r"(?<![a-z0-9])(x86_64|amd64|i[3-6]86|aarch64|arm64)(?![a-z0-9])")
_ARCH_SPELLINGS = {"amd64": "x86_64", "arm64": "aarch64",
                   "i386": "i686", "i486": "i686", "i586": "i686"}
# The 32-bit architecture whose programs a machine runs beside its own.
_COMPANION_ARCH = {"x86_64": "i686"}


def _machine() -> str:
    """This machine's architecture, as the kernel names it."""
    return os.uname().machine


def _icd_arch(path: Path) -> tuple[str, str | None]:
    """The architecture a manifest's name carries ("" for none) and the word size it states."""
    named = _ICD_NAME_ARCH.search(path.name.lower())
    arch = _ARCH_SPELLINGS.get(named.group(1), named.group(1)) if named else ""
    try:
        return arch, str(json.loads(path.read_text(errors="replace"))["ICD"]["library_arch"])
    except (OSError, ValueError, LookupError, TypeError):
        return arch, None


def _icd_rank(path: Path) -> int | None:
    """0 for a manifest named for this machine, 1 for one that names none, None for another's."""
    arch, bits = _icd_arch(path)
    if arch not in ("", _machine()):
        return None
    if bits not in (None, "64" if sys.maxsize > 2 ** 32 else "32"):
        return None
    return 0 if arch else 1


def _companion_rank(path: Path) -> int | None:
    """0 for the manifest this machine's 32-bit programs load beside its own, None for any other."""
    second = _COMPANION_ARCH.get(_machine())
    arch, bits = _icd_arch(path)
    if second and ((arch == second and bits in (None, "32")) or (not arch and bits == "32")):
        return 0
    return None


def _icd_choice(folder: Path, rank: Callable[[Path], int | None]) -> Path | None:
    """The best-ranked NVIDIA manifest of a folder, the first by name among equals, or None."""
    ranked = sorted((r, str(f), f) for f in folder.glob("*nvidia*.json")
                    if (r := rank(f)) is not None)
    return ranked[0][2] if ranked else None


def _nvidia_icd() -> str | None:
    """The NVIDIA Vulkan manifests to pin, ":"-joined: this machine's own, then its 32-bit one."""
    folders = [d for base in vulkan_icd_dirs() if (d := Path(base)).is_dir()]
    for folder in folders:
        own = _icd_choice(folder, _icd_rank)
        if own is None:
            continue
        pinned = [own]
        # A plain manifest that states no word size serves both; any other needs its 32-bit one.
        if _icd_arch(own) != ("", None):
            for beside in [folder] + [d for d in folders if d != folder]:
                second = _icd_choice(beside, _companion_rank)
                if second is not None and second != own:
                    pinned.append(second)
                    break
        return ":".join(str(f) for f in pinned)
    return None


def env_for(selector: str | int | None) -> dict[str, str]:
    """Environment that points rendering at the selected GPU; {} when nothing should change."""
    g = resolve(selector)
    if g is None:
        return {}
    if g.vendor == "nvidia":
        env = {
            "__NV_PRIME_RENDER_OFFLOAD": "1",
            "__GLX_VENDOR_LIBRARY_NAME": "nvidia",
            "__VK_LAYER_NV_optimus": "NVIDIA_only",
        }
        icd = _nvidia_icd()
        if icd:
            # Without the pinned manifests the Vulkan loader can enumerate another card first.
            env["VK_ICD_FILENAMES"] = icd
        return env
    # The "pci-" form is unambiguous when two cards share a vendor.
    slot = g.pci_slot
    if slot:
        return {"DRI_PRIME": "pci-" + slot.replace(":", "_").replace(".", "_")}
    return {"DRI_PRIME": "1"}


# Vulkan driver manifest names per vendor; the loader variables match these names, not devices.
VENDOR_ICD_MANIFESTS = {
    "nvidia": ("nvidia_icd.json", "nvidia_icd.x86_64.json", "nvidia_icd.i686.json"),
    "amd": ("radeon_icd.x86_64.json", "radeon_icd.i686.json", "radeon_icd.json",
            "amd_icd64.json", "amd_icd32.json"),
    "intel": ("intel_icd.x86_64.json", "intel_icd.i686.json",
              "intel_hasvk_icd.x86_64.json", "intel_hasvk_icd.i686.json"),
}


def _dri_prime_device(value: str) -> Gpu | None:
    """The card a DRI_PRIME value names, or None; a bare number names no physical card."""
    text = value.strip().rstrip("!").lower()
    if not text or text.isdecimal():
        return None
    tag = re.fullmatch(
        r"pci-([0-9a-f]{4})_([0-9a-f]{2})_([0-9a-f]{2})_([0-9a-f])", text)
    if tag:
        text = "{}:{}:{}.{}".format(*tag.groups())
    for g in gpus():
        if text in (g.pci_id.lower(), g.pci_slot.lower()):
            return g
    return None


def pin_agrees(selector: str | int | None, key: str, value: str) -> bool:
    """Whether a pinned GPU variable leaves a game on the GPU it selected; False when unproven."""
    game = resolve(selector)
    if game is None:
        return False
    if env_for(selector).get(key) == value:
        return True
    if key == "DRI_PRIME":
        pinned = _dri_prime_device(value)
        return pinned is not None and device_key(pinned) == device_key(game)
    manifests = VENDOR_ICD_MANIFESTS.get(game.vendor, ())
    if key == "VK_LOADER_DRIVERS_DISABLE":
        # A list of globs over manifest names: it must not disable the selected card's driver.
        globs = [g.strip() for g in value.split(",") if g.strip()]
        if not manifests:
            return False
        return not any(fnmatchcase(name, glob)
                       for name in manifests for glob in globs)
    if key == "VK_ICD_FILENAMES":
        # A list of manifests the loader uses: the selected card's driver must be on it.
        names = [Path(part).name for part in re.split(r"[:;]", value) if part]
        return any(name in manifests for name in names)
    # The NVIDIA offload variables agree only as the exact values the equality test covered.
    return False


GPU_PIN_NAMES = ("DRI_PRIME", "__NV_PRIME_RENDER_OFFLOAD",
                 "__GLX_VENDOR_LIBRARY_NAME", "__VK_LAYER_NV_optimus",
                 "VK_ICD_FILENAMES", "VK_LOADER_DRIVERS_DISABLE")


def sandbox_pins() -> dict[str, str]:
    """The GPU variables Steam's Flatpak overrides set; empty natively or with a profile script."""
    if profile_script():
        return {}
    try:
        if not env.flatpak:
            return {}
        assigned = flatpak.sandbox_environment(env.flatpak_app).assigned
    except Exception:       # unreadable overrides pin nothing we can name
        return {}
    return {key: assigned[key] for key in GPU_PIN_NAMES if assigned.get(key)}


def pinned_elsewhere(selector: str | int | None) -> bool:
    """Whether Steam's Flatpak overrides send rendering somewhere other than the selected GPU."""
    return any(not pin_agrees(selector, key, value)
               for key, value in sandbox_pins().items())


def default_game_gpu(interface_selector: str | int | None = None) -> Gpu | None:
    """The GPU a game with no saved choice is offered (offered_game_gpu)."""
    return offered_game_gpu(interface_selector)[0]


def offered_game_gpu(interface_selector: str | int | None = None,
                     ) -> tuple[Gpu | None, str]:
    """The GPU offered to a game with no saved choice, and what chose it ("" when unknown)."""
    interface = resolve(interface_selector)
    if interface is not None:
        return interface, "interface"
    shown = display_gpu()
    pins = sandbox_pins()
    if pins:
        kept = [g for g in gpus()
                if all(pin_agrees(g.card, key, value)
                       for key, value in pins.items())]
        if kept and not (shown and any(g.card == shown.card for g in kept)):
            return kept[0], "overrides"
    return shown, ("display" if shown is not None else "")


def profile_script() -> str:
    """An external profile helper that applies Flatpak overrides, if the user configured one."""
    # env.gpu_tool reads the environment, then the config file, as the launch script does.
    p = env.gpu_tool
    if p and os.access(p, os.X_OK):
        return p
    return ""


COMMANDS = """\
    winsteam-gpu list            what is present
    winsteam-gpu env <selector>  KEY=VALUE pairs to export, or nothing
    winsteam-gpu current         the selector matching the current override
    winsteam-gpu same <a> <b>    whether two selectors name the same GPU
    winsteam-gpu drives-display <selector>
                                 0 the desktop is shown on that GPU, 1 it is
                                 shown on another one, 3 cannot be told
    winsteam-gpu pinned-elsewhere <selector>
                                 0 Steam's Flatpak overrides pin rendering to
                                 another GPU than that one, 1 they do not
    winsteam-gpu pin-agrees <selector> <KEY=VALUE>
                                 whether a pinned variable keeps that GPU
    winsteam-gpu confirm <a> <b> confirm using GPU a instead of GPU b
    winsteam-gpu cef-resolve     how the Steam interface is rendered, as
                                 shell assignments for winsteam-cef.sh; 1
                                 when no GPU is selected that exists here
"""


def current_profile() -> str:
    """What the Flatpak override currently points at, as a vendor name; "auto" natively."""
    app = env.flatpak_app if perms.is_flatpak_backend(env) else ""
    if not app:
        return "auto"
    try:
        r = subprocess.run(["flatpak", "override", "--user", "--show", app],
                           capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return "auto"
    for line in (r.stdout or "").splitlines():
        if not line.startswith("DRI_PRIME="):
            continue
        val = line.split("=", 1)[1].strip()
        for g in gpus():
            if val in (g.pci_id, g.pci_slot,
                       "pci-" + g.pci_slot.replace(":", "_").replace(".", "_")):
                return g.vendor
    return "auto"


def confirm_alignment(interface_selector: str, game_selector: str) -> int:
    """Show the shared GPU warning and report whether alignment was accepted."""
    interface_gpu = resolve(interface_selector)
    game_gpu = resolve(game_selector)
    if interface_gpu is None or game_gpu is None:
        return 2

    # Qt is imported only here: confirm is the one verb with a window.
    from PyQt6.QtWidgets import QApplication
    from winsteam.ui.theme import apply_app_theme
    from winsteam.ui.widgets import choose_gpu_alignment

    app = QApplication(sys.argv[:1])
    app.setApplicationName("WinSteam")
    apply_app_theme(app)
    # The shell caller can only force the interface GPU onto the game, so only that is offered.
    choice = choose_gpu_alignment(
        None,
        device_label(interface_gpu),
        device_label(game_gpu),
        pinned_elsewhere(game_selector),
        can_move_interface=False,
    )
    return 0 if choice == "use_interface_for_game" else 1


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else "list"
    if cmd == "list":
        print(describe())
        return 0
    if cmd == "current":
        print(current_profile())
        return 0
    if cmd == "env":
        if len(argv) < 3:
            return 2
        environment = env_for(argv[2])
        if not environment:
            return 1
        print(" ".join(f"{k}={v}" for k, v in environment.items()))
        return 0
    if cmd == "same":
        if len(argv) < 4:
            return 2
        return 0 if same_device(argv[2], argv[3]) else 1
    if cmd == "drives-display":
        if len(argv) < 3:
            return 2
        answer = drives_display(argv[2])
        return 3 if answer is None else (0 if answer else 1)
    if cmd == "pinned-elsewhere":
        if len(argv) < 3:
            return 2
        return 0 if pinned_elsewhere(argv[2]) else 1
    if cmd == "pin-agrees":
        if len(argv) < 4 or "=" not in argv[3]:
            return 2
        key, value = argv[3].split("=", 1)
        return 0 if pin_agrees(argv[2], key, value) else 1
    if cmd == "confirm":
        if len(argv) < 4:
            return 2
        return confirm_alignment(argv[2], argv[3])
    if cmd == "cef-resolve":
        # Imported here: compat imports this module, and no other verb needs it.
        from winsteam import compat

        values, code = compat.cef_resolve(
            os.environ.get("WINSTEAM_CEF_MODE") or "software",
            os.environ.get("WINSTEAM_CEF_GPU", ""),
            tool=os.environ.get("WINSTEAM_TOOL", ""),
            tool_dir=os.environ.get("WINSTEAM_TOOL_DIR") or None,
            frame_limit=os.environ.get("WINSTEAM_CEF_FRAME_LIMIT") or "120")
        print("\n".join(f"{name}={shlex.quote(value)}"
                        for name, value in values.items()))
        return code
    print(COMMANDS, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
