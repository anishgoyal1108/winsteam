"""The compatibility index behind the build dropdowns, and how the Steam interface is rendered."""

from __future__ import annotations

import filecmp
import os
from pathlib import Path

from winsteam import gpu
from winsteam.env import env
# The parser lives with the code that writes the index, so both read one schema.
from winsteam_compat import (FOREIGN, MALFORMED, UNREACHABLE, Index,
                             index_address_off, merge_indexes,
                             native_cross_gpu, refresh_index, whitelisted)

CACHE_NAME = "compat-index.json"

# The ways a fetch ends with the published index asked for and not read.
INDEX_NOT_READ = (UNREACHABLE, MALFORMED, FOREIGN)


def index_files() -> list[Path]:
    """Newest first: the fetched copy unless fetching is off, then the one that shipped."""
    shipped = Path(env.home) / "patches" / CACHE_NAME
    if index_address_off(env.compat_index_url):
        return [shipped]
    return [Path(env.cache) / CACHE_NAME, shipped]


def load_index() -> Index:
    """tag -> {status, fingerprint, reason, cef_gpu, epoch}, empty when nothing is readable."""
    return merge_indexes(index_files())


def wineland_releases() -> list[str]:
    """Whitelisted build tags, newest first, read from the index files without waiting."""
    return whitelisted(load_index())


CEF_PAYLOAD = ("win32u.so", "winewayland.so")


def _setting(name: str, default: str = "") -> str:
    """A WINSTEAM_* setting as the shell scripts see it: the environment beats the config file."""
    return os.environ.get(name) or env.cfg.get(name) or default


def cef_force_gpu() -> bool:
    """WINSTEAM_CEF_FORCE_GPU=1 waives the acceleration rules below; no window offers it."""
    return _setting("WINSTEAM_CEF_FORCE_GPU", "0") == "1"


def cef_payload_active(tool_dir: str | Path | None = None) -> bool:
    """Whether a build's two libraries are byte-identical to this tree's cross-GPU CEF payload."""
    if tool_dir is None:
        tool_dir = env.tool_dir
        if tool_dir is None:
            return False
    tool = Path(tool_dir)
    payload = Path(env.home) / "patches" / "data" / "wine-cross-gpu-cef"
    installed = tool / "files" / "lib" / "wine" / "x86_64-unix"
    try:
        return all(filecmp.cmp(payload / name, installed / name, shallow=False)
                   for name in CEF_PAYLOAD)
    except OSError:
        return False


def cef_gpu_usable(tool_dir: str | Path | None = None) -> bool:
    """Whether GPU acceleration of the Steam interface can take effect in a build."""
    if cef_force_gpu():
        return True
    if cef_payload_active(tool_dir):
        return True
    if tool_dir is None:
        tool_dir = env.tool_dir
    return tool_dir is not None and native_cross_gpu(tool_dir)


def cef_interface_gpu(config) -> str:
    """The selector of the GPU the accelerated Steam interface is drawn on, or "" for software."""
    if config.get("WINSTEAM_CEF_MODE", "software") != "gpu":
        return ""
    selector = config.get("WINSTEAM_CEF_GPU", "").strip()
    if not cef_gpu_usable() or cef_cross_gpu(selector):
        return ""
    return selector


OFF_DISPLAY = "display"
PINNED_ELSEWHERE = "sandbox"
# The interface renders on a GPU the desktop is not shown on; the payload carries its frames.
BRIDGED = "bridged"


def cef_cross_gpu_state(selector: str | None) -> str:
    """An interface GPU's relation to the display: "", BRIDGED, or why acceleration is dropped."""
    raw = _cef_off_display(selector)
    if raw and cef_payload_active():
        return BRIDGED
    return raw


def _cef_off_display(selector: str | None) -> str:
    """OFF_DISPLAY or PINNED_ELSEWHERE when the interface is known not to be on a display GPU."""
    if cef_force_gpu():
        return ""
    if not selector:
        return ""
    if gpu.drives_display(selector) is False:
        return OFF_DISPLAY
    if gpu.resolve(selector) is not None and gpu.pinned_elsewhere(selector):
        return PINNED_ELSEWHERE
    return ""


def cef_cross_gpu(selector: str | None) -> bool:
    """Whether acceleration is dropped for this interface GPU: OFF_DISPLAY or PINNED_ELSEWHERE."""
    return cef_cross_gpu_state(selector) not in ("", BRIDGED)


# What the client start's decision line says about each reason.
CROSS_WHY = {
    OFF_DISPLAY: "the desktop is shown on another GPU",
    PINNED_ELSEWHERE: "Steam's Flatpak overrides pin rendering to another GPU",
}
SOFTWARE_FLAG = "-cef-disable-gpu"


def cef_frame_limit(value: str) -> tuple[str, str]:
    """(DXVK_CONFIG addition, decision-line text) for a WINSTEAM_CEF_FRAME_LIMIT value."""
    if value in ("0", "off"):
        return "", ""
    if not value or not value.isascii() or not value.isdigit():
        return "", (f"; not limited: WINSTEAM_CEF_FRAME_LIMIT={value} is not "
                    "a number of frames")
    return (f"[steamwebhelper.exe];dxgi.maxFrameRate={value}",
            f", limited to {value} frames a second")


def cef_resolve(mode: str, selector: str, *, tool: str = "",
                tool_dir: str | Path | None = None,
                frame_limit: str = "120") -> tuple[dict[str, str], int]:
    """How the interface is rendered at a client start: (values winsteam-cef.sh exports, status)."""
    values = dict.fromkeys(("WINSTEAM_CEF_FLAG", "WINSTEAM_CEF_ENV",
                            "WINSTEAM_CEF_RESOLVED", "WINSTEAM_CEF_DXVK_CONFIG",
                            "WINSTEAM_CEF_CROSS_WHY"), "")

    def software(why: str) -> tuple[dict[str, str], int]:
        values.update(WINSTEAM_CEF_FLAG=SOFTWARE_FLAG,
                      WINSTEAM_CEF_RESOLVED=f"software ({why})")
        return values, 0

    if mode == "software":
        return software("configured")
    if mode != "gpu":
        return software(f"invalid mode '{mode}'")
    if not cef_gpu_usable(tool_dir):
        return software("GPU acceleration is configured, but the cross-GPU "
                        f"CEF payload is not installed in {tool or 'this build'} "
                        "and that build cannot do without it")
    why = CROSS_WHY.get(_cef_off_display(selector), "")
    values["WINSTEAM_CEF_CROSS_WHY"] = why
    if why and not cef_payload_active(tool_dir):
        return software(f"GPU acceleration is configured on {selector}, but "
                        f"{why}: accelerating the interface from a GPU the "
                        "desktop is not shown on overloads the desktop "
                        "compositor")
    environment = gpu.env_for(selector) if selector else {}
    if not environment:
        values["WINSTEAM_CEF_RESOLVED"] = ("GPU acceleration needs a valid "
                                           "GPU selection")
        return values, 1
    values["WINSTEAM_CEF_ENV"] = " ".join(f"{key}={value}" for key, value
                                          in environment.items())
    resolved = f"GPU acceleration, {selector}"
    if why:
        # Not a fallback: the log line names the longer path the frames take.
        resolved += f", shown through system memory ({why})"
        dxvk, said = cef_frame_limit(frame_limit)
        values["WINSTEAM_CEF_DXVK_CONFIG"] = dxvk
        resolved += said
    values["WINSTEAM_CEF_RESOLVED"] = resolved
    return values, 0


def refresh_outcome(force: bool = False,
                    timeout: int = 10) -> tuple[str, str]:
    """Fetch a newer index, at most once a day unless `force`; (outcome, a sentence about it)."""
    return refresh_index(env.compat_index_url,
                         Path(env.cache) / CACHE_NAME,
                         Path(env.home) / "patches" / CACHE_NAME,
                         force=force, timeout=timeout)
