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

The committed copy under patches/ ships with the package. When
WINSTEAM_COMPAT_INDEX_URL is set, a fresher copy is fetched into the cache and
takes precedence per tag, which is how a new release becomes known without
shipping a new package.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from winsteam.env import env
# The parser lives with the code that writes the index, so a schema change
# cannot leave the two halves reading it differently. Both files sit in the
# same directory in every layout -- the repo, and /usr/lib/winsteam -- so this
# import works wherever the other one does.
from winsteam_compat import (SCHEMA, cef_gpu_of, merge_indexes,
                             native_cross_gpu, read_index, status_of,
                             whitelisted)

SUPPORTED = "supported"
INCOMPATIBLE = "incompatible"
UNKNOWN = "unknown"

CACHE_NAME = "compat-index.json"


def index_files() -> list[Path]:
    """Newest-first: the fetched copy, then the one that shipped."""
    return [Path(env.cache) / CACHE_NAME,
            Path(env.home) / "patches" / CACHE_NAME]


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


def refresh(timeout: int = 15) -> bool:
    """Fetch a newer index, if this install was told where one lives.

    Off unless WINSTEAM_COMPAT_INDEX_URL is set, so nothing here reaches the
    network by default. Failure is silent by design: an unreachable index
    degrades to the copy that shipped, which is exactly the pre-index
    behaviour.
    """
    import os

    url = os.environ.get("WINSTEAM_COMPAT_INDEX_URL", "").strip()
    if not url:
        return False
    cache = Path(env.cache) / CACHE_NAME
    scratch = cache.with_suffix(".json.new")
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        result = subprocess.run(
            ["curl", "-fsSL", "--max-time", str(timeout), "-o", str(scratch),
             url], capture_output=True, text=True, timeout=timeout + 5)
        if result.returncode != 0:
            return False
        # Parsed before it replaces anything: half a download, or an HTML
        # error page served with a 200, must not evict a working index.
        if not read_index(scratch):
            scratch.unlink(missing_ok=True)
            return False
        scratch.replace(cache)
        return True
    except (OSError, subprocess.SubprocessError):
        scratch.unlink(missing_ok=True)
        return False
