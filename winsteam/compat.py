"""What the build dropdowns know about Wine ABI compatibility, before a
320 MB download decides it for them.

`patches/30-wine-cross-gpu-cef.sh` replaces two Wine unix libraries with
prebuilt ones, so it can only be applied to a release whose internal ABI
matches the build those libraries came from. That verdict is a measurement of
the extracted tree -- `winsteam_compat.py` -- which necessarily happens after
the release has been downloaded and unpacked.

The index closes that gap and nothing else. It is a small JSON file recording
what a fingerprint of each measured release came out as, and the dropdowns
offer *only* the whitelisted entries: a release that has not been measured
compatible is not shown at all, instead of being offered and failing an
install ten minutes later. It is still a *hint*: a stale entry, a re-tagged
upstream release or an index from another payload must never be able to wave
a mismatched payload through, so the patch module ignores it entirely and
measures for itself.

The committed copy under patches/ ships with the package. A fresher copy is
fetched from WINSTEAM_COMPAT_INDEX_URL (by default the same file on the
default branch of WinSteam's repository) into the cache and takes precedence
per tag, which is how a release measured later becomes known without shipping
a new package. A copy measured against other patches than the installed ones
is not read (winsteam_compat.patchset), and `off` turns the fetch off.

Nothing here runs on the way to starting Steam or a game: winsteam-update.sh
asks the address from `check` and `update`, at most once a day, and the
settings window asks when its button is pressed.
"""

from __future__ import annotations

from pathlib import Path

from winsteam.env import env
# The parser lives with the code that writes the index, so a schema change
# cannot leave the two halves reading it differently. Both files sit in the
# same directory in every layout -- the repo, and /usr/lib/winsteam -- so this
# import works wherever the other one does.
from winsteam_compat import (FOREIGN, INDEX_OK, MALFORMED, SCHEMA,
                             UNREACHABLE, Index, cef_gpu_of,
                             index_address_off, merge_indexes,
                             native_cross_gpu, refresh_index, status_of,
                             whitelisted)

SUPPORTED = "supported"
INCOMPATIBLE = "incompatible"
UNKNOWN = "unknown"

CACHE_NAME = "compat-index.json"

# The ways a fetch ends with the published index asked for and not read.
INDEX_NOT_READ = (UNREACHABLE, MALFORMED, FOREIGN)


def index_files() -> list[Path]:
    """Newest-first: the fetched copy, then the one that shipped. With
    fetching turned off the fetched copy is not read either, the same as
    winsteam-update.sh."""
    shipped = Path(env.home) / "patches" / CACHE_NAME
    if index_address_off(env.compat_index_url):
        return [shipped]
    return [Path(env.cache) / CACHE_NAME, shipped]


def load_index() -> Index:
    """tag -> {status, fingerprint, reason, cef_gpu, epoch}, empty when
    nothing is readable."""
    return merge_indexes(index_files())


CEF_PAYLOAD = ("win32u.so", "winewayland.so")


def _setting(name: str, default: str = "") -> str:
    """A WINSTEAM_* setting as the shell scripts see it: winsteam-env.sh
    exports every WINSTEAM_* line of the config file, a variable in the
    environment beats the file, and an empty one counts as unset."""
    import os

    return os.environ.get(name) or env.cfg.get(name) or default


def cef_force_gpu() -> bool:
    """WINSTEAM_CEF_FORCE_GPU=1: the acceleration rules below are waived,
    for measuring them. Not a setting the windows offer."""
    return _setting("WINSTEAM_CEF_FORCE_GPU", "0") == "1"


def cef_payload_active(tool_dir: str | Path | None = None) -> bool:
    """Whether the cross-GPU CEF payload is installed in a build.

    What `patches/30-wine-cross-gpu-cef.sh active` answers: the build's two
    installed libraries are byte-identical to the payload this tree carries.
    A payload an earlier WinSteam installed is not active: nothing can vouch
    for it any more. Defaults to the configured build.
    """
    import filecmp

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
    """Whether GPU acceleration of the Steam interface can take effect.

    What `patches/30-wine-cross-gpu-cef.sh usable` answers: the payload is
    installed, or the build's own winewayland does not need it. Or
    WINSTEAM_CEF_FORCE_GPU=1 waives the fallback (cef_force_gpu).
    """
    if cef_force_gpu():
        return True
    if cef_payload_active(tool_dir):
        return True
    if tool_dir is None:
        tool_dir = env.tool_dir
    return tool_dir is not None and native_cross_gpu(tool_dir)


def cef_interface_gpu(config) -> str:
    """The selector of the GPU an accelerated Steam interface is drawn on,
    or "" when the interface is not accelerated.

    `config` is the settings as read_config returns them. The conditions are
    the ones Launcher.ensure_gpu_alignment and winsteam-game.sh apply before
    they tie a game to the interface GPU: the mode is "gpu", acceleration can
    take effect in the build, and the selected GPU does not drop it. Big
    Picture follows the same rules as desktop mode (winsteam-cef.sh).
    """
    if config.get("WINSTEAM_CEF_MODE", "software") != "gpu":
        return ""
    selector = config.get("WINSTEAM_CEF_GPU", "").strip()
    if not cef_gpu_usable() or cef_cross_gpu(selector):
        return ""
    return selector


OFF_DISPLAY = "display"
PINNED_ELSEWHERE = "sandbox"
# Not a reason to drop anything: the interface renders on a GPU the desktop
# is not shown on, and the installed payload carries its frames across.
BRIDGED = "bridged"


def cef_cross_gpu_state(selector: str | None) -> str:
    """How an accelerated interface on this GPU relates to the display: ""
    when it is drawn on a GPU the desktop is shown on (or that cannot be
    told), BRIDGED when it is not and the payload carries it across, else
    the reason acceleration is dropped (see cef_cross_gpu_reason).

    Settings shows a note for every non-empty answer; only the last two mean
    software rendering.
    """
    raw = _cef_off_display(selector)
    if raw and cef_payload_active():
        return BRIDGED
    return raw


def cef_cross_gpu_reason(selector: str | None) -> str:
    """Why a configured GPU acceleration is dropped for this interface GPU:
    OFF_DISPLAY, PINNED_ELSEWHERE, or "" when it is not dropped. With the
    cross-GPU payload installed it never is: see cef_cross_gpu_state.
    """
    state = cef_cross_gpu_state(selector)
    return "" if state == BRIDGED else state


def _cef_off_display(selector: str | None) -> str:
    """Whether the interface is known not to render on a display GPU:
    OFF_DISPLAY, PINNED_ELSEWHERE or "".

    With the interface on one GPU and the display on another, the Steam window kept the
    desktop compositor at about 26 of 32 cores from its first frame, in
    desktop mode as much as in Big Picture (measured 2026-11-26 on
    wineland-11.0-20261124, RTX 5090 and RX 9060 XT).

    OFF_DISPLAY: the selected GPU is known not to be one the desktop is shown
    on. PINNED_ELSEWHERE: Steam's Flatpak overrides send rendering to another
    GPU than the selected one, so the selection says nothing about where the
    interface would be drawn, whatever the desktop answers. Only what is
    known counts: a selector that names no GPU drops nothing, and a desktop
    that cannot be asked is not OFF_DISPLAY. WINSTEAM_CEF_FORCE_GPU=1
    waives both.
    """
    if cef_force_gpu():
        return ""
    if not selector:
        return ""
    from winsteam import gpu

    if gpu.drives_display(selector) is False:
        return OFF_DISPLAY
    if gpu.resolve(selector) is not None and gpu.pinned_elsewhere(selector):
        return PINNED_ELSEWHERE
    return ""


def cef_cross_gpu(selector: str | None) -> bool:
    """Whether cef_cross_gpu_reason has a reason."""
    return bool(cef_cross_gpu_reason(selector))


# What the client start's decision line says about each reason.
CROSS_WHY = {
    OFF_DISPLAY: "the desktop is shown on another GPU",
    PINNED_ELSEWHERE: "Steam's Flatpak overrides pin rendering to another GPU",
}
SOFTWARE_FLAG = "-cef-disable-gpu"


def cef_frame_limit(value: str) -> tuple[str, str]:
    """For an interface accelerated across GPUs: (what to add to
    DXVK_CONFIG, what to add to the decision line) for a
    WINSTEAM_CEF_FRAME_LIMIT value. 0 or off is no limit; DXVK applies a
    [steamwebhelper.exe] section to that program alone, so the games the
    client starts are not limited."""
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
    """How the Steam client's interface is rendered at a client start.

    The values winsteam-cef.sh exports, by name: WINSTEAM_CEF_FLAG (the
    client argument, or ""), WINSTEAM_CEF_ENV (the GPU's environment),
    WINSTEAM_CEF_RESOLVED (one line for the logs), WINSTEAM_CEF_DXVK_CONFIG
    (the frame limit) and WINSTEAM_CEF_CROSS_WHY (why the interface is not
    on a display GPU, said also when the payload carries it across). With
    them 0, or 1 when acceleration could take effect but the selection names
    no GPU here: the client is not started then.

    "gpu" is software when the build cannot present across GPUs
    (cef_gpu_usable), or when the interface would not render on a GPU the
    desktop is shown on and the payload is not there to carry it
    (_cef_off_display, cef_payload_active). Big Picture has no rule of its
    own. The saved preference is never changed here.
    """
    from winsteam import gpu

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
        # Not a fallback: the frames take the longer way, and a log shows
        # which path was measured.
        resolved += f", shown through system memory ({why})"
        dxvk, said = cef_frame_limit(frame_limit)
        values["WINSTEAM_CEF_DXVK_CONFIG"] = dxvk
        resolved += said
    values["WINSTEAM_CEF_RESOLVED"] = resolved
    return values, 0


def refresh_outcome(force: bool = False,
                    timeout: int = 10) -> tuple[str, str]:
    """Fetch a newer index; (outcome, a sentence saying how it went).

    The outcome is one of winsteam_compat's: updated, unchanged, fresh, off,
    unreachable, malformed, foreign. Asked at most once a day unless `force`.
    Failure changes nothing: an unreachable or refused index leaves the
    copies that are here deciding as before.

    This waits for the network, up to `timeout` seconds. The one caller in
    a window is the settings button, which is pressed to ask; everything
    else goes through winsteam-update.sh in a process of its own.
    """
    return refresh_index(env.compat_index_url,
                         Path(env.cache) / CACHE_NAME,
                         Path(env.home) / "patches" / CACHE_NAME,
                         force=force, timeout=timeout)


def refresh(force: bool = False, timeout: int = 10) -> bool:
    """Whether the fetched copy is now as new as the address has: the bool
    form of refresh_outcome, kept for the checks that only ask that. The
    other names here are winsteam_compat's own."""
    return refresh_outcome(force, timeout)[0] in INDEX_OK
