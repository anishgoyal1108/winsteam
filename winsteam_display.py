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
from dataclasses import dataclass
import os
import re
import shutil
import subprocess
from pathlib import Path

DRM = Path("/sys/class/drm")
TIMEOUT = 8          # every compositor call is bounded; none of them may hang


# ---------------------------------------------------------------------------
# EDID: what the monitor itself claims
# ---------------------------------------------------------------------------
def _edid_hdr(edid: bytes):
    """(hdr_capable, [eotf names]) from the CTA-861 HDR static metadata block.

    Extended tag 0x06 inside a data block of type 7. Its first payload byte is
    a bitmask of supported electro-optical transfer functions; PQ or HLG is
    what "this monitor does HDR" actually means.
    """
    if len(edid) < 128:
        return False, []
    eotf = None
    for off in range(128, len(edid), 128):
        blk = edid[off:off + 128]
        if len(blk) < 4 or blk[0] != 0x02:
            continue
        # A monitor can report a truncated block, or one whose declared
        # length runs past its end. Reading past it would take out the whole
        # display listing for one bad EDID.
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
    if eotf is None:
        return False, []
    names = []
    if eotf & 0x01:
        names.append("SDR")
    if eotf & 0x02:
        names.append("HDR")
    if eotf & 0x04:
        names.append("PQ")
    if eotf & 0x08:
        names.append("HLG")
    return bool(eotf & 0x0C), names          # PQ or HLG means real HDR


def _connector_name(sysfs_name: str) -> str:
    """card1-DP-2 -> DP-2, which is what every compositor calls it."""
    return sysfs_name.split("-", 1)[1] if "-" in sysfs_name else sysfs_name


@dataclass(frozen=True)
class Output:
    """One connector: capability from EDID, live state from the compositor."""

    name: str
    connected: bool = False
    hdr_capable: bool = False
    eotf: tuple = ()
    hdr_enabled: bool | None = None
    wcg_enabled: bool | None = None
    source: str = ""


def drm_outputs():
    """Every connector the kernel knows about. Works with no compositor."""
    out = []
    try:
        entries = sorted(DRM.glob("card*-*"))
    except OSError:
        return out
    for c in entries:
        name = _connector_name(c.name)
        if name.lower().startswith("writeback"):
            continue
        try:
            status = (c / "status").read_text().strip()
        except OSError:
            continue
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
def backend():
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


def _run(cmd, timeout=TIMEOUT):
    try:
        return subprocess.run(cmd, capture_output=True, text=True,
                              timeout=timeout)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# per-compositor state
# ---------------------------------------------------------------------------
def _kde_state():
    r = _run(["kscreen-doctor", "-j"])
    if not r or r.returncode != 0:
        return {}
    try:
        data = json.loads(r.stdout)
    except Exception:
        return {}
    if not isinstance(data, dict):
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
        state[name] = {
            "hdr_enabled": bool(hdr) if hdr is not None else None,
            "wcg_enabled": bool(wcg) if wcg is not None else None,
        }
    return state


def _hypr_state():
    r = _run(["hyprctl", "-j", "monitors"])
    if not r or r.returncode != 0:
        return {}
    try:
        mons = json.loads(r.stdout)
    except Exception:
        return {}
    if not isinstance(mons, list):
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
    r = _run(["swaymsg", "-t", "get_outputs", "-r"])
    if not r or r.returncode != 0:
        return {}
    try:
        outs = json.loads(r.stdout)
    except Exception:
        return {}
    if not isinstance(outs, list):
        return {}
    outs = [o for o in outs if isinstance(o, dict)]
    return {o.get("name"): {
        "hdr_enabled": bool(o.get("hdr")) if "hdr" in o else None,
        "wcg_enabled": None,
    } for o in outs if o.get("name")}


def outputs():
    """Connectors with capability from EDID and live state from the compositor.

    EDID is the authority on what the panel can do; the compositor is the
    authority on what is currently on. Neither alone is enough.
    """
    base = {}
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
                                     "hdr_capable": False, "eotf": [],
                                     "hdr_enabled": None, "wcg_enabled": None,
                                     "source": b})
        rec.update({k: v for k, v in st.items() if v is not None})
        rec["source"] = b
    return [Output(**record)
            for record in sorted(base.values(), key=lambda r: r["name"])]


# ---------------------------------------------------------------------------
# turning it on
# ---------------------------------------------------------------------------
def set_hdr(names, enable=True, wcg=True):
    """Switch HDR for one or more outputs. Returns [(name, ok, detail)].

    Several outputs are handled in one call because a multi-monitor setup wants
    them to change together, not one game-launch at a time.
    """
    if isinstance(names, str):
        names = [names]
    names = [n for n in names if n]
    if not names:
        return []
    b = backend()
    verb = "enable" if enable else "disable"
    results = []

    if b == "kde":
        # One invocation so the compositor applies them as a single change;
        # kscreen-doctor exits 0 for an unknown output, so the caller checks
        # the name against the enumeration rather than trusting the exit code.
        args = []
        for n in names:
            args.append(f"output.{n}.hdr.{verb}")
            if wcg:
                args.append(f"output.{n}.wcg.{verb}")
        r = _run(["kscreen-doctor"] + args, timeout=20)
        ok = bool(r) and r.returncode == 0
        detail = (r.stderr or r.stdout or "").strip()[-200:] if r else "no output"
        for n in names:
            results.append((n, ok, detail))
        return results

    if b == "hyprland":
        for n in names:
            r = _run(["hyprctl", "keyword", "monitor",
                      f"{n},preferred,auto,1,bitdepth,10,cm,"
                      + ("hdr" if enable else "srgb")], timeout=20)
            results.append((n, bool(r) and r.returncode == 0,
                            (r.stdout or "").strip()[-200:] if r else ""))
        return results

    if b == "sway":
        for n in names:
            r = _run(["swaymsg", "output", n, "hdr", "on" if enable else "off"],
                     timeout=20)
            results.append((n, bool(r) and r.returncode == 0,
                            (r.stderr or r.stdout or "").strip()[-200:] if r else ""))
        return results

    if b == "gnome":
        for n in names:
            results.append((n, False,
                            "GNOME has no supported command line for HDR. "
                            "Turn it on in Settings > Displays."))
        return results

    for n in names:
        results.append((n, False,
                        "No supported way to switch HDR was found for this "
                        "desktop."))
    return results


def describe():
    b = backend()
    lines = [f"compositor backend: {b}"]
    for o in outputs():
        state = []
        if o.hdr_enabled is not None:
            state.append("hdr " + ("on" if o.hdr_enabled else "off"))
        if o.wcg_enabled is not None:
            state.append("wcg " + ("on" if o.wcg_enabled else "off"))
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
# makes an HDR swapchain work at all.
NVIDIA_HDR_NATIVE = (595, 58, 3)

# Redirectable for the same reason DRM is: so this can be read anywhere.
NVIDIA_VERSION = Path("/proc/driver/nvidia/version")


def nvidia_driver_version():
    """(major, minor, patch) or None when no NVIDIA driver is loaded."""
    p = NVIDIA_VERSION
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


def nvidia_needs_hdr_layer():
    """True when an NVIDIA driver is present and predates native HDR WSI."""
    v = nvidia_driver_version()
    if v is None:
        return False
    return v < NVIDIA_HDR_NATIVE


# Where a Vulkan loader looks for implicit layers. The Flatpak entries matter
# because the games run inside the Flatpak Steam: a layer installed only on the
# host is not on the loader's path there, so "the package is installed" and
# "the game can use it" are different questions.
LAYER_SEARCH_ROOTS = (
    Path("/usr/share/vulkan/implicit_layer.d"),
    Path("/usr/local/share/vulkan/implicit_layer.d"),
    Path("/etc/vulkan/implicit_layer.d"),
    Path.home() / ".local/share/vulkan/implicit_layer.d",
    Path("/var/lib/flatpak/runtime"),
    Path.home() / ".local/share/flatpak/runtime",
)


def _tool_layer_roots():
    """Layers the selected Proton build carries itself.

    These are not on the loader's path to begin with. Proton puts them there
    when their variable asks for it, one add_vk_implicit_layer call per layer,
    so a layer found here is available even though a plain layer listing inside
    the sandbox does not show it.
    """
    try:
        from winsteam_env import env

        return (Path(env.tool_dir) / "files/share",)
    except Exception:
        return ()


def layer_installed(enable_variable):
    """Whether an implicit Vulkan layer switched on by this variable is present.

    Matched by what a layer manifest declares rather than by package or file
    name, because the same layer ships under several names. The Flatpak roots
    are searched too: the games run inside the Steam Flatpak, so a layer
    installed only on the host is not on the loader's path there.
    """
    for root in (*LAYER_SEARCH_ROOTS, *_tool_layer_roots()):
        if not root.is_dir():
            continue
        for manifest in root.rglob("*.json"):
            try:
                text = manifest.read_text(errors="replace")
            except OSError:
                continue
            if enable_variable in text:
                return True
    return False


def hdr_layer_installed():
    """Whether a layer that ENABLE_HDR_WSI actually switches on is present.

    Matched by what the layer manifest says rather than by package or file
    name: the layer has shipped as vk-hdr-layer, vk-hdr-layer-kwin6 and
    VkLayer_FROG_hdr_wsi, and every one of them declares the same enable
    variable. Warning "install vk-hdr-layer" at someone who already has it,
    under a different name, is worse than not warning at all.
    """
    return layer_installed("ENABLE_HDR_WSI")


if __name__ == "__main__":
    # Diagnostic dump, not a supported command.
    print(describe())
    v = nvidia_driver_version()
    if v:
        print(f"\nnvidia driver: {'.'.join(map(str, v))}"
              f"  needs vk-hdr-layer: {nvidia_needs_hdr_layer()}"
              f"  hdr layer installed: {hdr_layer_installed()}")
    else:
        print("\nnvidia driver: not loaded")
