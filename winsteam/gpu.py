"""GPU enumeration and render-device selection, without assuming a particular
machine's hardware.

WHY THIS EXISTS
---------------
The first version hardcoded one machine: a PCI id for "the compositor GPU", and
a profile switch that offered exactly "amd" or "nvidia" as though every system
has one of each. That is wrong even on the machine it was written for, which
has three GPUs (a discrete AMD, an AMD integrated, and an NVIDIA).

So: enumerate what is actually present, and let a game pick a device by an
index or a vendor rather than by a name that only meant something here.

HOW A DEVICE IS SELECTED
------------------------
Two mechanisms, because the drivers differ:

  Mesa (AMD, Intel)   DRI_PRIME=<pci-id> picks the render node.
  NVIDIA              __NV_PRIME_RENDER_OFFLOAD=1 plus
                      __GLX_VENDOR_LIBRARY_NAME=nvidia, and for Vulkan
                      VK_ICD_FILENAMES pinned to the NVIDIA ICD so the loader
                      does not enumerate a different card first.

Under Flatpak the same thing is expressed as a sandbox override instead, which
is why an external profile script is used when one is configured: it can set
overrides that outlive this process. Natively there is no sandbox, so the
variables are simply exported into the session.
"""
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

DRM = Path("/sys/class/drm")
VULKAN_ICD_DIRS = ("/usr/share/vulkan/icd.d", "/etc/vulkan/icd.d",
                   "/usr/local/share/vulkan/icd.d")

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
    """Every render-capable GPU, in kernel card order.

    Reads sysfs rather than shelling out to lspci so it works in a minimal
    container and needs no extra package.
    """
    out: list[Gpu] = []
    try:
        cards = sorted(DRM.glob("card[0-9]*"),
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
        # boot_vga holds 0 or 1; it marks the GPU the firmware booted on, which
        # is not the same as integrated. An earlier version tested whether the
        # FILE existed, which is true for every PCI GPU, so the flag it produced
        # was always False and told nobody anything. There is no portable way
        # to identify an integrated part across vendors, so nothing is claimed.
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
    """The GPU that owns a connected connector, i.e. the one presenting the
    desktop. Used as the default choice, because rendering on the card that is
    already scanning out avoids a cross-GPU copy of every frame."""
    try:
        for conn in sorted(DRM.glob("card[0-9]*-*")):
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


def describe() -> str:
    rows = gpus()
    if not rows:
        return "no GPUs found in /sys/class/drm"
    lines = []
    for i, g in enumerate(rows):
        lines.append(f"  [{i}] {g.card:<7} {g.vendor:<7} {g.pci_id:<10} "
                     f"driver={g.driver or '-':<10} slot={g.pci_slot}"
                     f"{'  boot' if g.boot_vga else ''}")
    return "\n".join(lines)


def resolve(selector: str | int | None) -> Gpu | None:
    """Map a profile selector onto a GPU record, or None.

    Accepts what a user would actually write: a vendor name, an index, a PCI
    id, or a card name. "auto" and "" mean "change nothing", which is the
    default so that a machine with one GPU never has anything imposed on it.
    """
    if selector is None or selector == "" or selector in ("auto", "default"):
        return None
    rows = gpus()
    sel = str(selector).strip().lower()
    # isdecimal, not isdigit: int() rejects superscripts and the like, and the
    # selector comes from a config file the user edits by hand.
    if sel.isdecimal() and int(sel) < len(rows):
        return rows[int(sel)]
    for g in rows:
        if sel in (g.card, g.pci_id, g.pci_slot):
            return g
    # A vendor with several cards: prefer the one driving the display, which
    # is a signal that can actually be checked, unlike guessing at which part
    # is integrated.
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


def _nvidia_icd() -> str | None:
    """Path to the NVIDIA Vulkan ICD, or None."""
    for base in VULKAN_ICD_DIRS:
        d = Path(base)
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*nvidia*.json")):
            return str(f)
    return None


def env_for(selector: str | int | None) -> dict[str, str]:
    """Environment that points rendering at the selected GPU.

    Returns {} when nothing should change, which is the common case: most
    machines have one GPU and need no steering at all.
    """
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
            # Without pinning the ICD the Vulkan loader can still enumerate
            # another card first, which defeats the whole selection.
            env["VK_ICD_FILENAMES"] = icd
        return env
    # Mesa drivers take a PCI id here; the "pci-" form is what recent Mesa
    # documents and it is unambiguous when two cards share a vendor.
    slot = g.pci_slot
    if slot:
        return {"DRI_PRIME": "pci-" + slot.replace(":", "_").replace(".", "_")}
    return {"DRI_PRIME": "1"}


def profile_script() -> str:
    """An external profile helper, if the user configured one.

    Flatpak needs overrides that outlive this process, so a machine using the
    sandbox can point at a script that applies them. Nothing here depends on
    that script existing.
    """
    p = os.environ.get("WINSTEAM_GPU_TOOL", "")
    if p and os.access(p, os.X_OK):
        return p
    return ""


COMMANDS = """\
    winsteam-gpu list            what is present
    winsteam-gpu env <selector>  KEY=VALUE pairs to export, or nothing
    winsteam-gpu current         the selector matching the current override
    winsteam-gpu same <a> <b>    whether two selectors name the same GPU
    winsteam-gpu confirm <a> <b> confirm using GPU a instead of GPU b
"""


def current_profile() -> str:
    """What the Flatpak override currently points at, as a vendor name.

    Only meaningful under Flatpak; a native install has no persistent override
    to read back, so it reports "auto".
    """
    from winsteam import perms
    app = os.environ.get("WINSTEAM_FLATPAK_APP", "")
    if not app or not perms.is_flatpak_backend():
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

    from PyQt6.QtWidgets import QApplication
    from winsteam.theme import apply_app_theme
    from winsteam.ui import choose_gpu_alignment

    app = QApplication(sys.argv[:1])
    app.setApplicationName("WinSteam")
    apply_app_theme(app)
    choice = choose_gpu_alignment(
        None,
        device_label(interface_gpu),
        device_label(game_gpu),
    )
    # The shell caller can only force the interface GPU onto the game, so
    # "use_game_for_interface" and "cancel" both mean "do not proceed" here.
    return 0 if choice == "use_interface_for_game" else 1


def main() -> int:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "list"
    if cmd == "list":
        print(describe())
        return 0
    if cmd == "current":
        print(current_profile())
        return 0
    if cmd == "env":
        if len(sys.argv) < 3:
            return 2
        environment = env_for(sys.argv[2])
        if not environment:
            return 1
        print(" ".join(f"{k}={v}" for k, v in environment.items()))
        return 0
    if cmd == "same":
        if len(sys.argv) < 4:
            return 2
        return 0 if same_device(sys.argv[2], sys.argv[3]) else 1
    if cmd == "confirm":
        if len(sys.argv) < 4:
            return 2
        return confirm_alignment(sys.argv[2], sys.argv[3])
    print(COMMANDS)
    return 2


if __name__ == "__main__":
    sys.exit(main())
