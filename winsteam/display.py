"""Display enumeration and HDR control that does not assume a desktop.

WHY THIS EXISTS
---------------
The first version of this tool called kscreen-doctor directly. That works on
KDE and nowhere else, and it also assumed every machine has an HDR-capable
monitor. Both assumptions are invisible until someone runs it on GNOME, on a
wlroots compositor, or on a laptop panel with no HDR at all, at which point the
HDR switch silently does nothing and the game runs in SDR with no explanation.

Two separate questions, answered separately:

  CAN this output do HDR?    From the monitor's EDID, read out of DRM sysfs.
                             No compositor involved, so it is the same answer
                             on every desktop and works with none running.

  TURN HDR on for it.        Compositor specific, because there is no common
                             protocol for it yet. One backend per compositor,
                             and an honest "unsupported" when there is no way
                             to do it rather than a command that returns 0
                             while doing nothing.

BACKENDS
--------
  kde        kscreen-doctor output.<name>.hdr.enable and .wcg.enable
  hyprland   hyprctl keyword monitor ...,cm,hdr  (Hyprland 0.45+)
  sway       swaymsg output <name> hdr on        (wlroots colour management)
  gnome      detected, but Mutter exposes no supported CLI for this, so the
             user is told to use Settings rather than being lied to
  none       enumeration still works; control reports unsupported

WCG
---
Wide colour gamut is a separate switch from HDR on KDE. Enabling HDR without it
gives the brightness range but leaves the colour primaries at sRGB, which is
why this sets both by default.
"""
import json
from collections.abc import Sequence
from dataclasses import dataclass
import os
import re
import shutil
import subprocess
from pathlib import Path

from winsteam.game_env.options import NVIDIA_HDR_NATIVE
from winsteam.vulkan_layers import layer_installed
# The DRM tree, and its WINSTEAM_SYS_DRM override, have one owner: the cards
# and the connectors are read from the same tree.
from winsteam.gpu import drm_root

TIMEOUT = 8          # every compositor call is bounded; none of them may hang


# ---------------------------------------------------------------------------
# EDID: what the monitor itself claims
# ---------------------------------------------------------------------------
def _edid_eotf(edid: bytes):
    """The CTA-861 HDR static-metadata EOTF bitmask, or None if not present."""
    eotf = None
    for off in range(128, len(edid), 128):
        blk = edid[off:off + 128]
        if len(blk) < 4 or blk[0] != 0x02:
            continue
        # A monitor can report a truncated block, or one whose declared length
        # runs past its end. Reading past it would take out the whole display
        # listing for one bad EDID.
        end = min(blk[2], len(blk))
        i = 4
        while i < end:
            tag = (blk[i] >> 5) & 0x07
            ln = blk[i] & 0x1F
            if ln == 0 or i + ln >= len(blk):
                break
            if tag == 7 and ln >= 2 and blk[i + 1] == 0x06:
                eotf = blk[i + 2]
            i += ln + 1
    return eotf


def _edid_hdr(edid: bytes) -> tuple[bool, tuple[str, ...]]:
    """(hdr_capable, (eotf names)) from the CTA-861 HDR static metadata block.

    Extended tag 0x06 inside a data block of type 7. Its first payload byte is
    a bitmask of supported electro-optical transfer functions; PQ or HLG is
    what "this monitor does HDR" actually means.
    """
    if len(edid) < 128:
        return False, ()
    eotf = _edid_eotf(edid)
    if eotf is None:
        return False, ()
    names = []
    if eotf & 0x01:
        names.append("SDR")
    if eotf & 0x02:
        names.append("HDR")
    if eotf & 0x04:
        names.append("PQ")
    if eotf & 0x08:
        names.append("HLG")
    return bool(eotf & 0x0C), tuple(names)   # PQ or HLG means real HDR


def _connector_name(sysfs_name: str) -> str:
    """card1-DP-2 -> DP-2, which is what every compositor calls it."""
    return sysfs_name.split("-", 1)[1] if "-" in sysfs_name else sysfs_name


@dataclass(frozen=True)
class Output:
    """One connector: capability from EDID, live state from the compositor."""

    name: str
    connected: bool = False
    hdr_capable: bool = False
    eotf: tuple[str, ...] = ()
    hdr_enabled: bool | None = None
    wcg_enabled: bool | None = None
    source: str = ""


def drm_outputs() -> list[dict]:
    """Every connector the kernel knows about. Works with no compositor."""
    out: list[dict] = []
    try:
        entries = sorted(drm_root().glob("card*-*"))
    except OSError:
        return out  # no readable DRM tree means no connectors to list
    for c in entries:
        name = _connector_name(c.name)
        if name.lower().startswith("writeback"):
            continue
        try:
            status = (c / "status").read_text().strip()
        except OSError:
            continue  # a connector with no status is one we cannot report
        edid = b""
        try:
            edid = (c / "edid").read_bytes()
        except OSError:
            pass
        capable, eotf = _edid_hdr(edid)
        out.append({
            "name": name,
            "connected": status == "connected",
            "hdr_capable": capable,
            "eotf": eotf,
            "hdr_enabled": None,     # only a compositor can answer this
            "wcg_enabled": None,
            "source": "drm",
        })
    return out


# ---------------------------------------------------------------------------
# which compositor, if any
# ---------------------------------------------------------------------------
def backend() -> str:
    desk = (os.environ.get("XDG_CURRENT_DESKTOP", "") + " "
            + os.environ.get("XDG_SESSION_DESKTOP", "")).lower()
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and shutil.which("hyprctl"):
        return "hyprland"
    if os.environ.get("SWAYSOCK") and shutil.which("swaymsg"):
        return "sway"
    if "kde" in desk or "plasma" in desk:
        return "kde" if shutil.which("kscreen-doctor") else "none"
    if "gnome" in desk:
        return "gnome"
    # No session variables, e.g. run from a plain shell: fall back to whatever
    # control tool is installed rather than giving up.
    for name, tool in (("kde", "kscreen-doctor"), ("hyprland", "hyprctl"),
                       ("sway", "swaymsg")):
        if shutil.which(tool):
            return name
    return "none"


def _tool_env() -> dict[str, str]:
    """The environment for a desktop tool: ours without the Qt platform chosen for our windows."""
    return {k: v for k, v in os.environ.items() if k != "QT_QPA_PLATFORM"}


def _run(cmd, timeout=TIMEOUT):
    try:
        return subprocess.run(cmd, capture_output=True, text=True,
                              timeout=timeout, env=_tool_env())
    except (OSError, subprocess.SubprocessError):
        return None


# ---------------------------------------------------------------------------
# per-compositor state
# ---------------------------------------------------------------------------
def _json(cmd, expect, timeout=TIMEOUT):
    """Run a compositor query and decode its JSON, or None on any failure."""
    r = _run(cmd, timeout=timeout)
    if not r or r.returncode != 0:
        return None
    try:
        data = json.loads(r.stdout)
    except ValueError:
        return None
    return data if isinstance(data, expect) else None


def _kde_state():
    data = _json(["kscreen-doctor", "-j"], dict)
    if data is None:
        return {}
    state = {}
    for o in data.get("outputs", []):
        if not isinstance(o, dict):
            continue
        name = o.get("name")
        if not name:
            continue
        hdr = o.get("hdrEnabled")
        if hdr is None:
            hdr = o.get("hdr")
        wcg = o.get("wcgEnabled")
        if wcg is None:
            wcg = o.get("wideColorGamut")
        if wcg is None:
            wcg = o.get("wcg")
        state[name] = {
            "hdr_enabled": bool(hdr) if hdr is not None else None,
            "wcg_enabled": bool(wcg) if wcg is not None else None,
        }
    return state


def _hypr_state():
    mons = _json(["hyprctl", "-j", "monitors"], list)
    if mons is None:
        return {}
    state = {}
    for m in mons:
        if not isinstance(m, dict):
            continue
        name = m.get("name")
        if not name:
            continue
        cm = str(m.get("currentFormat", "")) + str(m.get("cm", ""))
        state[name] = {
            "hdr_enabled": "hdr" in cm.lower() or bool(m.get("hdr")),
            "wcg_enabled": None,
        }
    return state


def _sway_state():
    outs = _json(["swaymsg", "-t", "get_outputs", "-r"], list)
    if outs is None:
        return {}
    outs = [o for o in outs if isinstance(o, dict)]
    return {o.get("name"): {
        "hdr_enabled": bool(o.get("hdr")) if "hdr" in o else None,
        "wcg_enabled": None,
    } for o in outs if o.get("name")}


def outputs() -> list[Output]:
    """Connectors with capability from EDID and live state from the compositor.

    EDID is the authority on what the panel can do; the compositor is the
    authority on what is currently on. Neither alone is enough.
    """
    base: dict[str, dict] = {}
    for o in drm_outputs():
        # Two cards can expose the same connector name (a render GPU and a
        # scanout GPU both showing DP-1). The connected one is the display
        # the user is actually looking at.
        prior = base.get(o["name"])
        if prior is None or (o["connected"] and not prior["connected"]):
            base[o["name"]] = o
    b = backend()
    live = {"kde": _kde_state, "hyprland": _hypr_state,
            "sway": _sway_state}.get(b, dict)()
    for name, st in live.items():
        rec = base.setdefault(name, {"name": name, "connected": True,
                                     "hdr_capable": False, "eotf": (),
                                     "hdr_enabled": None, "wcg_enabled": None,
                                     "source": b})
        rec.update({k: v for k, v in st.items() if v is not None})
        rec["source"] = b
    return [Output(**record)
            for record in sorted(base.values(), key=lambda r: r["name"])]


def desktop_outputs(rows: Sequence[Output] | None = None) -> set[str] | None:
    """The names of the outputs the running compositor reported, or None
    when it cannot be asked or did not answer.

    A connected connector is not always part of the desktop. A capture device
    on a card that only renders, or a monitor kept for a virtual machine, is
    plugged in and has an EDID like any other, and the compositor shows
    nothing on it. Its own list is what says which outputs it drives; where
    there is no such list, nothing is ruled out.
    """
    rows = outputs() if rows is None else rows
    names = {o.name for o in rows if o.source not in ("", "drm")}
    return names or None


def hdr_skip_reason(output: Output, driven: set[str] | None,
                    enable: bool = True) -> str | None:
    """Why the HDR switch passes over `output`, or None when it acts on it.

    `driven` is desktop_outputs() for the same rows. The answer completes a
    sentence that starts with the output's name. winsteam_hdr.py skips by
    it, and the launcher warns by it, so the two cannot disagree.
    """
    # Connected is what matters: an output the desktop reports but has
    # nothing plugged into would otherwise read as fine.
    if not output.connected:
        return "is not connected"
    # Switching off stays permissive: for the outputs below it is a
    # harmless no-op.
    if not enable:
        return None
    if not output.hdr_capable:
        return "does not report HDR support in its EDID"
    if driven is not None and output.name not in driven:
        # Plugged in, and nothing of the desktop is on it: a capture device,
        # or a monitor something else uses. The compositor's tool exits 0
        # for an output it does not have, so without this the switch was
        # reported as done.
        return "is connected, but the desktop does not use it"
    return None


# ---------------------------------------------------------------------------
# the desktop's primary monitor
# ---------------------------------------------------------------------------
# Wine opens a game on its primary monitor, and takes the output at the
# top-left corner unless WAYLANDDRV_PRIMARY_MONITOR names another. The Proton
# build asks the desktop itself, but from inside Steam's runtime, where the
# desktop's tools do not exist (and, as a Flatpak, cannot be reached), so the
# answer never arrived and a game opened on the left-hand monitor whatever
# the desktop called primary. WinSteam asks out here, before the runtime.
#
# What "primary" means is the desktop's own notion and nothing else:
#   kde        the enabled, connected output with priority 1
#   gnome      the output Mutter flags as primary
#   hyprland   none: there is no such setting, so nothing is passed
#   sway       none, likewise
# The two that have one are read with the same query the Proton build makes.
PRIMARY_TIMEOUT = 3      # asked at every client start; a busy desktop is not waited for

_MUTTER_RESOURCES = (
    "busctl", "--user", "--json=short", "--timeout=2", "--auto-start=no",
    "--allow-interactive-authorization=no", "call",
    "org.gnome.Mutter.DisplayConfig", "/org/gnome/Mutter/DisplayConfig",
    "org.gnome.Mutter.DisplayConfig", "GetResources")


def _kde_primaries():
    data = _json(["kscreen-doctor", "-j"], dict, PRIMARY_TIMEOUT)
    if data is None or not isinstance(data.get("outputs"), list):
        return []
    return [o.get("name") for o in data["outputs"]
            if isinstance(o, dict) and o.get("connected") and o.get("enabled")
            and o.get("priority") == 1 and o.get("name")]


def _gnome_primaries():
    # GetResources: (serial, crtcs, outputs, modes, max width, max height).
    # An output is (id, winsys id, current crtc, possible crtcs, name, modes,
    # clones, properties); one with no crtc shows nothing.
    reply = _json(list(_MUTTER_RESOURCES), dict, PRIMARY_TIMEOUT)
    data = reply.get("data") if reply is not None else None
    if not isinstance(data, list) or len(data) != 6 or not isinstance(data[2], list):
        return []
    names = []
    for output in data[2]:
        if (not isinstance(output, list) or len(output) != 8
                or type(output[2]) is not int
                or not isinstance(output[7], dict)):
            return []
        primary = output[7].get("primary", {})
        if not isinstance(primary, dict):
            return []
        if output[2] >= 0 and primary.get("data") is True:
            names.append(output[4])
    return names


def primary_output() -> str | None:
    """The one output the desktop calls primary, or None.

    None when the desktop has no such notion, cannot be asked, or does not
    give exactly one usable name: a guess here would move a game to a monitor
    nobody chose.
    """
    names = {"kde": _kde_primaries,
             "gnome": _gnome_primaries}.get(backend(), list)()
    if len(names) == 1 and isinstance(names[0], str) and names[0]:
        return names[0]
    return None


# ---------------------------------------------------------------------------
# turning it on
# ---------------------------------------------------------------------------
def set_hdr(names: str | Sequence[str], enable: bool = True, wcg: bool = True) -> list[tuple[str, bool, str]]:
    """Switch HDR for one or more outputs. Returns [(name, ok, detail)].

    Several outputs are handled in one call because a multi-monitor setup wants
    them to change together, not one game-launch at a time.
    """
    if isinstance(names, str):
        names = [names]
    names = [n for n in names if n]
    if not names:
        return []
    handler = {
        "kde": _set_hdr_kde,
        "hyprland": _set_hdr_hyprland,
        "sway": _set_hdr_sway,
        "gnome": _set_hdr_gnome,
    }.get(backend(), _set_hdr_unsupported)
    return handler(names, enable, wcg)


def _set_hdr_kde(names, enable, wcg):
    # One invocation so the compositor applies them as a single change;
    # kscreen-doctor exits 0 for an unknown output, so the caller checks the
    # name against the enumeration rather than trusting the exit code.
    verb = "enable" if enable else "disable"
    args = []
    for n in names:
        args.append(f"output.{n}.hdr.{verb}")
        if wcg:
            args.append(f"output.{n}.wcg.{verb}")
    r = _run(["kscreen-doctor"] + args, timeout=20)
    ok = bool(r) and r.returncode == 0
    detail = (r.stderr or r.stdout or "").strip()[-200:] if r else "no output"
    return [(n, ok, detail) for n in names]


def _set_hdr_hyprland(names, enable, wcg):
    results = []
    for n in names:
        r = _run(["hyprctl", "keyword", "monitor",
                  f"{n},preferred,auto,1,bitdepth,10,cm,"
                  + ("hdr" if enable else "srgb")], timeout=20)
        results.append((n, bool(r) and r.returncode == 0,
                        (r.stdout or "").strip()[-200:] if r else ""))
    return results


def _set_hdr_sway(names, enable, wcg):
    results = []
    for n in names:
        r = _run(["swaymsg", "output", n, "hdr", "on" if enable else "off"],
                 timeout=20)
        results.append((n, bool(r) and r.returncode == 0,
                        (r.stderr or r.stdout or "").strip()[-200:] if r else ""))
    return results


def _set_hdr_gnome(names, enable, wcg):
    return [(n, False,
             "GNOME has no supported command line for HDR. "
             "Turn it on in Settings > Displays.") for n in names]


def _set_hdr_unsupported(names, enable, wcg):
    return [(n, False,
             "No supported way to switch HDR was found for this "
             "desktop.") for n in names]


def describe() -> str:
    b = backend()
    lines = [f"compositor backend: {b}"]
    rows = outputs()
    driven = desktop_outputs(rows)
    for o in rows:
        state = []
        if o.hdr_enabled is not None:
            state.append("hdr " + ("on" if o.hdr_enabled else "off"))
        if o.wcg_enabled is not None:
            state.append("wcg " + ("on" if o.wcg_enabled else "off"))
        if o.connected and driven is not None and o.name not in driven:
            state.append("not used by the desktop")
        lines.append(
            f"  {o.name:<14} {'connected' if o.connected else 'disconnected':<13}"
            f" hdr-capable={'yes' if o.hdr_capable else 'no':<3}"
            f" {'/'.join(o.eotf) or '-':<14} {' '.join(state)}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# NVIDIA: HDR needs a layer on older drivers
# ---------------------------------------------------------------------------
# Wayland HDR on NVIDIA went through vk-hdr-layer until the driver gained
# native support. Before that release the layer plus ENABLE_HDR_WSI=1 is what
# makes an HDR swapchain work at all. The release, NVIDIA_HDR_NATIVE, is
# written once, beside the option texts that name it
# (winsteam.game_env.options), and imported at the top of this file.

# Redirectable for the same reason the DRM tree is: so this can be read anywhere.
NVIDIA_VERSION = Path("/proc/driver/nvidia/version")


def nvidia_driver_version() -> tuple[int, int, int] | None:
    """(major, minor, patch) or None when no NVIDIA driver is loaded."""
    # WINSTEAM_NVIDIA_VERSION_FILE names another file to read, for a tree
    # that describes a machine other than this one.
    p = Path(os.environ.get("WINSTEAM_NVIDIA_VERSION_FILE") or NVIDIA_VERSION)
    try:
        text = p.read_text(errors="replace")
    except OSError:
        return None
    # The open module writes "Kernel Module for x86_64  610.57.04", the
    # proprietary one "Kernel Module  580.95.05".
    m = re.search(
        r"Kernel Module(?:\s+for\s+\S+)?\s+([0-9]+)\.([0-9]+)(?:\.([0-9]+))?",
        text,
    )
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))


def nvidia_needs_hdr_layer() -> bool:
    """True when an NVIDIA driver is present and predates native HDR WSI."""
    v = nvidia_driver_version()
    if v is None:
        return False
    return v < NVIDIA_HDR_NATIVE


def hdr_layer_installed() -> bool:
    """Whether a layer that ENABLE_HDR_WSI actually switches on is present.

    Matched by what the layer manifest says rather than by package or file
    name: the layer has shipped as vk-hdr-layer, vk-hdr-layer-kwin6 and
    VkLayer_FROG_hdr_wsi, and every one of them declares the same enable
    variable. Warning "install vk-hdr-layer" at someone who already has it,
    under a different name, is worse than not warning at all.
    """
    return layer_installed("ENABLE_HDR_WSI")
