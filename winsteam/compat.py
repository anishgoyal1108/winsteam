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
                             UNREACHABLE, cef_gpu_of, index_address_off,
                             merge_indexes, native_cross_gpu, refresh_index,
                             status_of, whitelisted)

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


def load_index() -> dict[str, dict[str, str]]:
    """tag -> {status, fingerprint, reason}, empty when nothing is readable."""
    return merge_indexes(index_files())


def status(index: dict[str, dict[str, str]], tag: str) -> str:
    return status_of(index, tag)


def whitelist(index: dict[str, dict[str, str]]) -> list[str]:
    """The builds the dropdowns may offer, newest first.

    Everything listed has been measured against the bundled payload, which is
    why no entry needs a "(compatible)" suffix any more: a release that is
    not on the whitelist is simply not shown. See the whitelist-wineland
    skill for how a new release earns an entry.
    """
    return whitelisted(index)


CEF_PAYLOAD = ("win32u.so", "winewayland.so")


def cef_payload_active(tool_dir: str | Path | None = None) -> bool:
    """Whether the cross-GPU CEF payload is installed in a build.

    The Python spelling of `patches/30-wine-cross-gpu-cef.sh active`: the two
    payload libraries are byte-identical to the build's own. Defaults to the
    configured build.
    """
    import filecmp

    tool = Path(tool_dir) if tool_dir is not None else Path(env.tool_dir)
    payload = Path(env.home) / "patches" / "data" / "wine-cross-gpu-cef"
    installed = tool / "files" / "lib" / "wine" / "x86_64-unix"
    try:
        return all(filecmp.cmp(payload / name, installed / name, shallow=False)
                   for name in CEF_PAYLOAD)
    except OSError:
        return False


def cef_gpu_usable(tool_dir: str | Path | None = None) -> bool:
    """Whether GPU acceleration of the Steam interface can take effect.

    The same rule winsteam-cef.sh applies when it resolves the mode
    (`patches/30-wine-cross-gpu-cef.sh usable`): the payload is installed,
    the build's own winewayland does not need it, or
    WINSTEAM_CEF_FORCE_GPU=1 waives the fallback.
    """
    import os

    if os.environ.get("WINSTEAM_CEF_FORCE_GPU", "0") == "1":
        return True
    if cef_payload_active(tool_dir):
        return True
    return native_cross_gpu(tool_dir if tool_dir is not None else env.tool_dir)


def cef_big_picture_software(uimode: str | None) -> bool:
    """Whether a configured GPU acceleration is dropped for this client UI mode.

    The same rule as winsteam_cef_big_picture_software in winsteam-cef.sh: a
    client started in Big Picture is software-rendered, because with GPU
    acceleration it kept the desktop compositor at about 29 of 32 cores
    (measured 2026-11-26, the UI on one GPU and the display on another).
    WINSTEAM_CEF_FORCE_GPU=1 waives it, and so does the cross-GPU payload:
    with it installed Big Picture was measured clean on the same pair.
    """
    import os

    if os.environ.get("WINSTEAM_CEF_FORCE_GPU", "0") == "1":
        return False
    if (uimode or "") != "bigpicture":
        return False
    return not cef_payload_active()


def cef_interface_gpu(config, uimode: str | None = None) -> str:
    """The selector of the GPU an accelerated Steam interface is drawn on,
    or "" when the interface of a client in this UI mode is not accelerated.

    `config` is the settings as read_config returns them. The conditions are
    the ones Launcher.ensure_gpu_alignment and winsteam-game.sh apply before
    they tie a game to the interface GPU: the mode is "gpu", acceleration can
    take effect in the build, the UI mode does not drop it, and neither does
    the selected GPU.
    """
    if config.get("WINSTEAM_CEF_MODE", "software") != "gpu":
        return ""
    selector = config.get("WINSTEAM_CEF_GPU", "").strip()
    if (not cef_gpu_usable() or cef_big_picture_software(uimode)
            or cef_cross_gpu(selector)):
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

    The same rule as winsteam_cef_cross_gpu in winsteam-cef.sh. With the
    interface on one GPU and the display on another, the Steam window kept the
    desktop compositor at about 26 of 32 cores from its first frame, in
    desktop mode as much as in Big Picture (measured 2026-11-26 on
    wineland-11.0-20261124, RTX 5090 and RX 9060 XT).

    OFF_DISPLAY: the selected GPU is known not to be one the desktop is shown
    on. PINNED_ELSEWHERE: Steam's Flatpak overrides send rendering to another
    GPU than the selected one, so the selection says nothing about where the
    interface would be drawn. Only what is known counts: a selector that
    names nothing, or a desktop that cannot be asked, drops nothing.
    WINSTEAM_CEF_FORCE_GPU=1 waives it.
    """
    import os

    if os.environ.get("WINSTEAM_CEF_FORCE_GPU", "0") == "1":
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
    """Whether the fetched copy is now as new as the address has."""
    return refresh_outcome(force, timeout)[0] in INDEX_OK
