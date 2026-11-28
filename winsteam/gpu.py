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


def drm_root() -> Path:
    """Where the DRM cards and connectors are listed.

    WINSTEAM_SYS_DRM overrides it, as WINSTEAM_SYS_HID does for the HID
    listing: a container's own /sys, or a tree describing another machine,
    can then be read by the same code and the same command line.
    """
    override = os.environ.get("WINSTEAM_SYS_DRM")
    return Path(override) if override else DRM


def vulkan_icd_dirs() -> tuple[str, ...]:
    """Where Vulkan driver manifests are looked for: the loader's usual
    places, or the colon-separated WINSTEAM_VULKAN_ICD_DIRS."""
    override = os.environ.get("WINSTEAM_VULKAN_ICD_DIRS")
    if override:
        return tuple(part for part in override.split(":") if part)
    return VULKAN_ICD_DIRS


# PCI vendor ids as the PCI-SIG assigns them, to a name a selector can use.
# A vendor that is not listed is still enumerated, under its hex id.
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
    """The cards behind the outputs the running compositor drives.

    A connected connector is not enough to go by: a card can have something
    plugged into it that the desktop does not use (a capture device on a
    render-only card, a monitor kept for a virtual machine). The compositor is
    asked which outputs it has, and those are matched to their cards. Empty
    when the compositor cannot be asked.

    Which outputs are the desktop's is display.desktop_outputs()'s to say,
    for the HDR list and the launch alike; of those, the ones whose
    connector has something connected count here.
    """
    # Imported here, not at the top: the other verbs of the GPU command line
    # do not need display's imports. A failed import is an error to see.
    from winsteam import display

    try:
        live = display.desktop_outputs(display.outputs()) or set()
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        # No compositor to ask, or an answer of the wrong shape ("outputs":
        # null), is an answer: no compositor. display already turns a
        # failed command or bad JSON into no answer.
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
    """Whether the selected GPU is one the desktop is shown on.

    None when that cannot be told: the selector names no GPU here, or the
    compositor cannot be asked and more than one card (or none) has a display
    attached. Callers treat None as "do not assume", never as False.
    """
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
    for base in vulkan_icd_dirs():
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


# The Vulkan driver manifests each vendor's cards are reached through, as the
# loader names them. VK_LOADER_DRIVERS_DISABLE and VK_ICD_FILENAMES are matched
# against file names like these, not against devices.
VENDOR_ICD_MANIFESTS = {
    "nvidia": ("nvidia_icd.json", "nvidia_icd.x86_64.json", "nvidia_icd.i686.json"),
    "amd": ("radeon_icd.x86_64.json", "radeon_icd.i686.json", "radeon_icd.json",
            "amd_icd64.json", "amd_icd32.json"),
    "intel": ("intel_icd.x86_64.json", "intel_icd.i686.json",
              "intel_hasvk_icd.x86_64.json", "intel_hasvk_icd.i686.json"),
}


def _dri_prime_device(value: str) -> Gpu | None:
    """The card a DRI_PRIME value names, or None when it names none here.

    Mesa takes a vendor:device pair, a "pci-0000_01_00_0" tag, or a bare
    number. The number counts from the card that would otherwise be used, so
    it says nothing about which physical card is meant.
    """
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
    """Whether a pinned GPU variable leaves a game on the GPU it selected.

    Steam's Flatpak overrides beat the environment WinSteam exports, so a GPU
    variable pinned there decides where the game renders. That only matters
    when it steers somewhere else: a pin that selects the same physical card,
    or disables only other vendors' drivers, changes nothing. Comparing the
    strings instead said "DRI_PRIME=10de:2b85 wins over this game's GPU
    choice" about a game that had chosen that very card by its PCI slot.

    False for anything that cannot be shown to agree, which keeps the warning.
    """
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
        # A list of globs over manifest names. It agrees as long as it does
        # not switch off the driver the selected card needs.
        from fnmatch import fnmatchcase
        globs = [g.strip() for g in value.split(",") if g.strip()]
        if not manifests:
            return False
        return not any(fnmatchcase(name, glob)
                       for name in manifests for glob in globs)
    if key == "VK_ICD_FILENAMES":
        # A list of manifests the loader uses instead of its search path. It
        # agrees when the selected card's driver is on the list; a list of
        # only another vendor's manifests leaves that card unreachable.
        names = [Path(part).name for part in re.split(r"[:;]", value) if part]
        return any(name in manifests for name in names)
    # __NV_PRIME_RENDER_OFFLOAD, __GLX_VENDOR_LIBRARY_NAME and
    # __VK_LAYER_NV_optimus only agree as the exact values env_for() sets for
    # an NVIDIA card, which the equality test above already covered.
    return False


GPU_PIN_NAMES = ("DRI_PRIME", "__NV_PRIME_RENDER_OFFLOAD",
                 "__GLX_VENDOR_LIBRARY_NAME", "__VK_LAYER_NV_optimus",
                 "VK_ICD_FILENAMES", "VK_LOADER_DRIVERS_DISABLE")


def sandbox_pins() -> dict[str, str]:
    """The GPU variables Steam's Flatpak overrides set, empty natively.

    Read from the override files themselves, the way the launcher's
    environment check does, so nothing is run to find out.

    Empty too with a GPU profile script (WINSTEAM_GPU_TOOL): the script
    rewrites the overrides for each game at launch, so what they hold now is
    the last game's card and not where the next game will render. Read as
    they were, a game set to another card was told "the overrides win"
    although the script would switch them. winsteam-game.sh does not warn
    about pins either when it has a script to run.
    """
    if profile_script():
        return {}
    try:
        from winsteam.env import env
        if not env.flatpak:
            return {}
        from winsteam import flatpak
        assigned = flatpak.sandbox_environment(env.flatpak_app).assigned
    except Exception:       # unreadable overrides pin nothing we can name
        return {}
    return {key: assigned[key] for key in GPU_PIN_NAMES if assigned.get(key)}


def pinned_elsewhere(selector: str | int | None) -> bool:
    """Whether Steam's Flatpak overrides send rendering somewhere other than
    the selected GPU.

    The sandbox has the last word on these variables, so a selection the
    overrides disagree with is not where anything started inside it renders.
    """
    return any(not pin_agrees(selector, key, value)
               for key, value in sandbox_pins().items())


def default_game_gpu(interface_selector: str | int | None = None) -> Gpu | None:
    """The GPU a game with no saved choice is offered (offered_game_gpu)."""
    return offered_game_gpu(interface_selector)[0]


def offered_game_gpu(interface_selector: str | int | None = None,
                     ) -> tuple[Gpu | None, str]:
    """The GPU a game with no saved choice is offered: the one it would
    start on if nothing were chosen for it, and what chose it: "interface",
    "overrides", "display", or "" when nothing can be told. The launcher
    says the first two on the card's row: the display card's row says
    so already.

    interface_selector is the GPU an accelerated Steam interface is drawn
    on, empty when the interface is not accelerated. A game inherits the
    client's graphics environment, so that GPU comes first; winsteam-game.sh
    gives a game with no GPU of its own the same one. Without it, Steam's
    Flatpak overrides decide where everything in the sandbox renders, and
    the GPU they leave a game on is the answer. Only then the display GPU,
    which avoids a cross-GPU copy of every frame.

    The display GPU used to be offered whatever the other two said. Where
    they point at another card, that made the first Play of every game ask
    "GPU settings do not match", and the answer was the choice the overrides
    beat (measured 2026-11-27).
    """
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
    """An external profile helper, if the user configured one.

    Flatpak needs overrides that outlive this process, so a machine using the
    sandbox can point at a script that applies them. Nothing here depends on
    that script existing.
    """
    # The environment, then the config file, as winsteam-env.sh has it: the
    # launch script reads the setting from either, and this answer has to
    # be the one the launch acts on.
    from winsteam.env import env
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
    """What the Flatpak override currently points at, as a vendor name.

    Only meaningful under Flatpak; a native install has no persistent override
    to read back, so it reports "auto".
    """
    from winsteam import perms
    from winsteam.env import env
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

    from PyQt6.QtWidgets import QApplication
    from winsteam.ui.theme import apply_app_theme
    from winsteam.ui.widgets import choose_gpu_alignment

    app = QApplication(sys.argv[:1])
    app.setApplicationName("WinSteam")
    apply_app_theme(app)
    # The shell caller can only force the interface GPU onto the game, so
    # the other answer is not offered (it was, and did what Cancel
    # does), and anything but that one means "do not proceed".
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
        # winsteam/compat.py decides, for the client start as for Settings
        # and Play; the inputs are the settings winsteam-env.sh exported.
        # Imported here: compat imports this module, and no other verb
        # needs it.
        import shlex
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
    print(COMMANDS)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
