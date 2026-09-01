"""Validate game environment settings against the installed Wineland stack.

The catalogue is based on the installed CachyOS Proton script, its DXVK and
vkd3d binaries, and the Wine-Wineland source used by WinSteam.  A name being
known does not mean it is useful for every renderer or GPU.
"""

from collections import defaultdict
from dataclasses import dataclass
import math
import re
from typing import Literal, Sequence

from winsteam_env_catalog import (
    AMD_ONLY,
    DXVK_ONLY,
    KNOWN_NAMES,
    MANAGED_GPU_NAMES,
    NVIDIA_ONLY,
    RETIRED,
    SHARED_DXGI,
    VKD3D_ONLY,
    WINED3D_ONLY,
)


CONFLICT: Literal["conflict"] = "conflict"
UNKNOWN: Literal["unknown"] = "unknown"
Severity = Literal["conflict", "unknown"]
EnvSource = Literal["global", "game"]
Renderer = Literal["", "d3d9", "opengl", "dxvk", "vkd3d", "vulkan"]
VALID_RENDERERS = frozenset({"", "d3d9", "opengl", "dxvk", "vkd3d", "vulkan"})
VALID_SOURCES = frozenset({"global", "game"})
VALID_SEVERITIES = frozenset({CONFLICT, UNKNOWN})


@dataclass(frozen=True)
class EnvEntry:
    key: str
    value: str
    source: EnvSource
    row: int | None = None

    def __post_init__(self) -> None:
        if self.source not in VALID_SOURCES:
            raise ValueError(f"unsupported environment source: {self.source!r}")


@dataclass(frozen=True)
class EnvIssue:
    severity: Severity
    category: str
    entry: EnvEntry
    reason: str

    def __post_init__(self) -> None:
        if self.severity not in VALID_SEVERITIES:
            raise ValueError(f"unsupported environment severity: {self.severity!r}")


FALSE_VALUES = frozenset({"", "0", "false", "no", "off", "disable", "disabled", "none", "never", "stock"})


def parse_env_text(text: str, source: EnvSource) -> list[EnvEntry]:
    """Parse only entries that are present. Missing options never become zero."""
    entries: list[EnvEntry] = []
    for token in (text or "").split():
        key, separator, value = token.partition("=")
        if separator and key:
            entries.append(EnvEntry(key.strip(), value.strip(), source))
    return entries


def serialize_env_entries(entries: Sequence[EnvEntry]) -> str:
    """Serialize ordered entries without collapsing conflicting assignments."""
    return " ".join(f"{entry.key}={entry.value}" for entry in entries)


def effective_env_values(entries: Sequence[EnvEntry]) -> dict[str, str]:
    """Collapse entries using the same last-assignment-wins launch ordering."""
    return {entry.key: entry.value for entry in entries}


def _is_known(key: str) -> bool:
    if key in KNOWN_NAMES or key in RETIRED or key in MANAGED_GPU_NAMES:
        return True
    return bool(
        re.fullmatch(r"DXVK_NVAPI_DRS_NGX_DLSS_(?:SR|FG|RR)_OVERRIDE(?:_RENDER_PRESET_SELECTION)?", key)
        or re.fullmatch(r"FAUDIO_LOG_[A-Z0-9_]+", key)
    )


def _is_enabled(value: str) -> bool:
    return value.strip().lower() not in FALSE_VALUES


def _source_name(entry: EnvEntry) -> str:
    if entry.source == "global":
        return "global settings"
    if entry.row is not None:
        return f"game row {entry.row + 1}"
    return "game settings"


def _renderer_name(renderer: Renderer) -> str:
    return {
        "d3d9": "DirectX 9 through DXVK",
        "dxvk": "DirectX 10 or 11 through DXVK",
        "vkd3d": "DirectX 12 through VKD3D",
        "vulkan": "native Vulkan",
        "opengl": "OpenGL through WineD3D",
    }[renderer] if renderer else "the selected renderer"


class _IssueCollector:
    def __init__(self) -> None:
        self.issues: list[EnvIssue] = []
        self._seen: set[tuple[EnvEntry, Severity, str, str]] = set()

    def add(
        self,
        entry: EnvEntry,
        severity: Severity,
        category: str,
        reason: str,
    ) -> None:
        marker = (entry, severity, category, reason)
        if marker in self._seen:
            return
        self._seen.add(marker)
        self.issues.append(EnvIssue(severity, category, entry, reason))

    def conflict_group(
        self,
        active: dict[str, EnvEntry],
        keys: Sequence[str],
        category: str,
        reason: str,
    ) -> None:
        present = [active[key] for key in keys if key in active]
        if len(present) < 2:
            return
        for entry in present:
            self.add(entry, CONFLICT, category, reason)


def _validate_policy_rules(entry: EnvEntry, collector: _IssueCollector) -> None:
    if entry.key in RETIRED:
        collector.add(entry, CONFLICT, "Unsupported option", RETIRED[entry.key])
    if entry.key in MANAGED_GPU_NAMES:
        collector.add(
            entry,
            CONFLICT,
            "GPU selection conflict",
            "WinSteam already selects the game GPU with the GPU profile above. A copy in ENV can select a second device or be overwritten when the Steam session starts. Remove it and use the GPU profile selector.",
        )
    if entry.key == "WINE_DISABLE_VULKAN_OPWR" and _is_enabled(entry.value):
        collector.add(
            entry,
            CONFLICT,
            "Window rendering conflict",
            "This disables other-process window rendering, which Wineland needs to keep launchers and the Steam interface visible. Remove this variable.",
        )
    if entry.key in {"PROTON_USE_SDL", "PROTON_PREFER_SDL"} and _is_enabled(entry.value):
        collector.add(
            entry,
            CONFLICT,
            "Controller input conflict",
            "This selects Wine's SDL2 controller path and disables hidraw. The configured Steam Controller needs the hidraw and Steam virtual gamepad path, so this can remove controller features.",
        )
    if entry.key == "PROTON_ENABLE_HIDRAW" and entry.value.strip() == "1":
        collector.add(
            entry,
            CONFLICT,
            "Controller input conflict",
            "A value of 1 enables raw HID for every device. Choose the controller in global Settings so WinSteam writes a scoped vendor and product ID instead.",
        )


def _validate_renderer_family(
    entry: EnvEntry,
    renderer: Renderer,
    collector: _IssueCollector,
) -> None:
    target = _renderer_name(renderer)
    key = entry.key
    family_rules = (
        (DXVK_ONLY, {"d3d9", "dxvk"}, f"{key} is read by DXVK, but this game is set to {target}. It will not control the selected renderer."),
        (VKD3D_ONLY, {"vkd3d"}, f"{key} is read by VKD3D, but this game is set to {target}. It will not control the selected renderer."),
        (SHARED_DXGI, {"d3d9", "dxvk", "vkd3d"}, f"{key} belongs to the DXVK DXGI layer used by DirectX games. This game is set to {target}, so the selected renderer will not read it."),
        (WINED3D_ONLY, {"opengl"}, f"{key} selects or configures WineD3D, but this game is set to {target}. It conflicts with the renderer selected above."),
    )
    for names, allowed, reason in family_rules:
        if key in names and renderer not in allowed:
            collector.add(entry, CONFLICT, "Renderer mismatch", reason)


def _validate_renderer_special(
    entry: EnvEntry,
    renderer: Renderer,
    collector: _IssueCollector,
) -> None:
    target = _renderer_name(renderer)
    key = entry.key
    if key == "LOW_LATENCY_LAYER":
        if renderer != "vulkan" and _is_enabled(entry.value):
            collector.add(entry, CONFLICT, "Renderer mismatch", f"LOW_LATENCY_LAYER is intended for native Vulkan games. This game is set to {target}, which has its own renderer-specific pacing path.")
        return
    if key.startswith("DXVK_NVAPI_") and key != "DXVK_NVAPI_VKREFLEX" and renderer not in {"d3d9", "dxvk", "vkd3d"}:
        collector.add(entry, CONFLICT, "Renderer mismatch", f"{key} is part of DXVK-NVAPI for DirectX games, but this game is set to {target}.")
    if key == "DXVK_NVAPI_VKREFLEX" and renderer not in {"d3d9", "dxvk", "vkd3d", "vulkan"}:
        collector.add(entry, CONFLICT, "Renderer mismatch", f"DXVK_NVAPI_VKREFLEX provides the NVIDIA Vulkan Reflex layer, but this game is set to {target}.")
    if key == "PROTON_FRAME_RATE" and renderer not in {"d3d9", "dxvk", "vkd3d"}:
        collector.add(entry, CONFLICT, "Renderer mismatch", f"PROTON_FRAME_RATE is converted into a DirectX frame cap by protonfixes, but this game is set to {target}.")


def _validate_renderer_rule(
    entry: EnvEntry,
    renderer: Renderer,
    collector: _IssueCollector,
) -> None:
    if not renderer:
        return
    _validate_renderer_family(entry, renderer, collector)
    _validate_renderer_special(entry, renderer, collector)


def _validate_vendor_rule(
    entry: EnvEntry,
    gpu_vendor: str,
    collector: _IssueCollector,
) -> None:
    vendor = gpu_vendor.lower()
    if not vendor:
        return
    dynamic_dlss = entry.key.startswith("DXVK_NVAPI_DRS_NGX_DLSS_")
    if (entry.key in NVIDIA_ONLY or dynamic_dlss) and vendor != "nvidia":
        collector.add(entry, CONFLICT, "GPU requirement", f"{entry.key} requires an NVIDIA game GPU, but the selected game GPU is {vendor.upper()}.")
    if entry.key in AMD_ONLY and vendor != "amd":
        collector.add(entry, CONFLICT, "GPU requirement", f"{entry.key} requires the AMD RDNA4 path, but the selected game GPU is {vendor.upper()}.")


def _validate_value_rule(entry: EnvEntry, collector: _IssueCollector) -> None:
    if entry.key == "PROTON_CLOAK_OCCLUDERS" and entry.value.strip().lower() not in {
        "off", "never", "none", "stock", "disable", "0", "cover", "auto",
        "on", "1", "true", "fs", "fullscreen", "always", "all", "force",
    }:
        collector.add(entry, CONFLICT, "Invalid value", "Wine-Wineland does not recognize this cloaking value. Use off, cover, fs, or always.")
    if entry.key == "DXVK_FRAME_PACE" and not re.fullmatch(
        r"(?:low-latency|max-frame-latency|min-latency|low-latency-vrr-[1-9][0-9]*)",
        entry.value.strip(),
    ):
        collector.add(entry, CONFLICT, "Invalid value", "DXVK does not recognize this pacing mode. Use low-latency, max-frame-latency, min-latency, or low-latency-vrr followed by the refresh rate.")
    if entry.key in {"DXVK_FRAME_RATE", "VKD3D_FRAME_RATE", "PROTON_FRAME_RATE"}:
        try:
            rate = float(entry.value)
            valid_rate = math.isfinite(rate) and rate >= 0
        except ValueError:
            valid_rate = False
        if not valid_rate:
            collector.add(entry, CONFLICT, "Invalid value", f"{entry.key} needs a non-negative frame rate. A value of 0 disables its limiter.")
    if entry.key == "VKD3D_LOW_LATENCY_OFFSET":
        try:
            valid_offset = 0 <= int(entry.value) <= 500
        except ValueError:
            valid_offset = False
        if not valid_offset:
            collector.add(entry, CONFLICT, "Invalid value", "VKD3D_LOW_LATENCY_OFFSET must be a whole number from 0 through 500 microseconds.")


def _validate_entry(
    entry: EnvEntry,
    renderer: Renderer,
    gpu_vendor: str,
    collector: _IssueCollector,
) -> None:
    if not _is_known(entry.key):
        collector.add(
            entry,
            UNKNOWN,
            "Unknown variable",
            "WinSteam could not find this name in the installed Proton, Wine-Wineland, DXVK, VKD3D, or NvPresent code. It may be game-specific, but WinSteam cannot verify it.",
        )
        return
    _validate_policy_rules(entry, collector)
    _validate_renderer_rule(entry, renderer, collector)
    _validate_vendor_rule(entry, gpu_vendor, collector)
    _validate_value_rule(entry, collector)


def _validate_duplicates(
    by_key: dict[str, list[EnvEntry]],
    collector: _IssueCollector,
) -> None:
    # A later per-game assignment wins over the global value. Preserve every
    # occurrence so a disagreement is visible instead of being hidden in a dict.
    for key, matching in by_key.items():
        if len({entry.value for entry in matching}) <= 1:
            continue
        settings = ", ".join(
            f"{_source_name(entry)} sets {entry.value!r}" for entry in matching
        )
        winner = matching[-1]
        reason = f"{key} has different values. {settings}. The last assignment from {_source_name(winner)} wins with {winner.value!r}. Remove the value that should not apply."
        for entry in matching:
            collector.add(entry, CONFLICT, "Conflicting values", reason)

    aliases = (
        ("PROTON_ENABLE_WAYLAND", "PROTON_USE_WAYLAND", "Both names control the same Wine Wayland mode, but their values disagree. The installed Proton script reads PROTON_USE_WAYLAND last, so keep one clear setting."),
        ("PROTON_USE_WINED3D", "PROTON_USE_WINED3D11", "Both names control the same WineD3D mode, but their values disagree. PROTON_USE_WINED3D takes priority in the installed Proton script, so keep one clear setting."),
    )
    for first, second, reason in aliases:
        if first not in by_key or second not in by_key:
            continue
        first_entry = by_key[first][-1]
        second_entry = by_key[second][-1]
        if _is_enabled(first_entry.value) == _is_enabled(second_entry.value):
            continue
        collector.add(first_entry, CONFLICT, "Conflicting aliases", reason)
        collector.add(second_entry, CONFLICT, "Conflicting aliases", reason)


def _validate_nvapi_conflicts(
    active: dict[str, EnvEntry],
    collector: _IssueCollector,
) -> None:
    smooth = active.get("NVPRESENT_ENABLE_SMOOTH_MOTION")
    dlss_fg = next(
        (entry for key, entry in active.items() if "DLSS_FG_OVERRIDE" in key),
        None,
    )
    if smooth and dlss_fg:
        reason = "NVIDIA Smooth Motion and native DLSS Frame Generation should not run together. This combination can lower performance and create visual artifacts. Choose one frame generation method."
        collector.add(smooth, CONFLICT, "Frame generation conflict", reason)
        collector.add(dlss_fg, CONFLICT, "Frame generation conflict", reason)

    nvapi_feature = next(
        (
            entry for key, entry in active.items()
            if key.startswith("DXVK_NVAPI_")
            or key.startswith("PROTON_DLSS_")
            or "DLSS_" in key
            or key in NVIDIA_ONLY
            or key == "DXVK_ENABLE_NVAPI"
        ),
        None,
    )
    for blocker, reason in (
        ("PROTON_DISABLE_NVAPI", "turns off the NVAPI path required by"),
        ("PROTON_HIDE_NVIDIA_GPU", "reports the GPU as AMD while this option needs"),
    ):
        blocked = active.get(blocker)
        if blocked and nvapi_feature:
            detail = f"{blocker} {reason} {nvapi_feature.key}. Remove one of these incompatible settings."
            collector.add(blocked, CONFLICT, "NVAPI conflict", detail)
            collector.add(nvapi_feature, CONFLICT, "NVAPI conflict", detail)


def _validate_prerequisites(
    active: dict[str, EnvEntry],
    collector: _IssueCollector,
) -> None:
    prerequisites = (
        ("DXVK_FRAME_PACE", "PROTON_DXVK_LOWLATENCY", "DXVK_FRAME_PACE exists only in the low-latency DXVK fork. Add PROTON_DXVK_LOWLATENCY=1 or remove this pacing option."),
        ("VKD3D_LOW_LATENCY_OFFSET", "PROTON_VKD3D_LOWLATENCY", "VKD3D_LOW_LATENCY_OFFSET exists only in the low-latency VKD3D fork. Add PROTON_VKD3D_LOWLATENCY=1 or remove the offset."),
        ("PROTON_MLFG_UPGRADE", "PROTON_FSR4_UPGRADE", "PROTON_MLFG_UPGRADE requires the FSR4 upgrade path. Add PROTON_FSR4_UPGRADE or remove MLFG."),
        ("PROTON_OPTISCALER_CONFIG", "PROTON_USE_OPTISCALER", "PROTON_OPTISCALER_CONFIG is only used when PROTON_USE_OPTISCALER is enabled."),
        ("PROTON_OPTISCALER_NAME", "PROTON_USE_OPTISCALER", "PROTON_OPTISCALER_NAME is only used when PROTON_USE_OPTISCALER is enabled."),
    )
    for dependent, requirement, reason in prerequisites:
        if dependent in active and requirement not in active:
            collector.add(active[dependent], CONFLICT, "Missing prerequisite", reason)

    no_32_bit = active.get("PROTON_NVIDIA_LIBS_NO_32BIT")
    library_keys = {
        "PROTON_NVIDIA_LIBS", "PROTON_NVIDIA_NVCUDA",
        "PROTON_NVIDIA_NVENC", "PROTON_NVIDIA_NVOPTIX",
    }
    if no_32_bit and not library_keys.intersection(active):
        collector.add(no_32_bit, CONFLICT, "Missing prerequisite", "PROTON_NVIDIA_LIBS_NO_32BIT only changes an enabled NVIDIA library layout. Enable the required NVIDIA libraries too, or remove this option.")


def _validate_frame_limiter_conflict(
    active: dict[str, EnvEntry],
    collector: _IssueCollector,
) -> None:
    mango = active.get("MANGOHUD_CONFIG")
    mango_has_cap = mango and re.search(
        r"(?:^|,)fps_limit\s*=\s*(?!0(?:,|$))[^,]+", mango.value
    )
    dxvk_config = active.get("DXVK_CONFIG")
    config_has_cap = dxvk_config and re.search(
        r"(?:dxgi|d3d9)\.maxFrameRate\s*=\s*(?!0(?:[;,]|$))[^;,]+",
        dxvk_config.value,
    )
    renderer_cap = (
        active.get("DXVK_FRAME_RATE")
        or active.get("VKD3D_FRAME_RATE")
        or active.get("PROTON_FRAME_RATE")
        or (dxvk_config if config_has_cap else None)
    )
    if not mango_has_cap or not renderer_cap:
        return
    reason = f"MangoHud and {renderer_cap.key} both limit frame rate. Two limiters can fight each other and worsen frame pacing. Set MangoHud fps_limit=0 or remove the renderer limiter."
    collector.add(mango, CONFLICT, "Frame limiter conflict", reason)
    collector.add(renderer_cap, CONFLICT, "Frame limiter conflict", reason)


def _validate_active_conflicts(
    active: dict[str, EnvEntry],
    collector: _IssueCollector,
) -> None:
    groups = (
        (("DXVK_HDR", "DXVK_NO_HDR"), "HDR conflict", "DXVK_HDR enables HDR while DXVK_NO_HDR disables it. Keep only the setting that matches the result you want."),
        (("PROTON_DISABLE_NVAPI", "PROTON_FORCE_NVAPI"), "NVAPI conflict", "PROTON_DISABLE_NVAPI disables NVAPI while PROTON_FORCE_NVAPI forces it on. These settings request opposite behavior."),
        (("PROTON_USE_WINED3D", "PROTON_DXVK_LOWLATENCY"), "Renderer conflict", "PROTON_USE_WINED3D replaces DXVK with WineD3D, while PROTON_DXVK_LOWLATENCY selects a DXVK build. Only one renderer can handle the game."),
        (("PROTON_USE_WINED3D", "PROTON_VKD3D_LOWLATENCY"), "Renderer conflict", "PROTON_USE_WINED3D selects WineD3D while PROTON_VKD3D_LOWLATENCY selects a VKD3D build. Only one renderer can handle the game."),
        (("PROTON_DXVK_SAREK", "PROTON_DXVK_LOWLATENCY"), "DXVK build conflict", "PROTON_DXVK_SAREK and PROTON_DXVK_LOWLATENCY select different DXVK builds for the same DLLs. Choose the build this game needs."),
        (("PROTON_DXVK_LOWLATENCY", "PROTON_VKD3D_LOWLATENCY", "LOW_LATENCY_LAYER"), "Low latency renderer conflict", "These options select low-latency paths for different renderers. Keep the option for this game's selected renderer so one Steam session does not install or enable unrelated pacing paths."),
        (("DXVK_FRAME_RATE", "VKD3D_FRAME_RATE", "PROTON_FRAME_RATE"), "Frame limiter conflict", "These variables are different frame-cap inputs. The installed protonfixes code gives DXVK_FRAME_RATE first priority, then VKD3D_FRAME_RATE, then PROTON_FRAME_RATE. Keep only the cap for the selected renderer."),
        (("WINE_ENABLE_HARDWARE_SCHEDULING", "WINE_DISABLE_HARDWARE_SCHEDULING"), "Hardware scheduling conflict", "One variable enables hardware scheduling while the other disables it. Keep only the behavior this game needs."),
    )
    for keys, category, reason in groups:
        collector.conflict_group(active, keys, category, reason)
    _validate_nvapi_conflicts(active, collector)
    _validate_prerequisites(active, collector)
    _validate_frame_limiter_conflict(active, collector)

    low_latency = active.get("PROTON_DXVK_LOWLATENCY")
    async_entry = active.get("DXVK_ASYNC")
    config_entry = active.get("DXVK_CONFIG")
    config_enables_async = config_entry and re.search(
        r"(?:^|[;,])\s*dxvk\.enableAsync\s*=\s*(?:true|1)(?:[;,]|$)",
        config_entry.value,
        re.IGNORECASE,
    )
    if low_latency and (async_entry or config_enables_async):
        reason = "PROTON_DXVK_LOWLATENCY forces DXVK async compilation off. Remove DXVK_ASYNC=1 and any dxvk.enableAsync=True setting so the environment does not request both behaviors."
        collector.add(low_latency, CONFLICT, "DXVK compilation conflict", reason)
        if async_entry:
            collector.add(async_entry, CONFLICT, "DXVK compilation conflict", reason)
        if config_enables_async:
            collector.add(config_entry, CONFLICT, "DXVK compilation conflict", reason)


def validate_environment(
    entries: Sequence[EnvEntry],
    renderer: Renderer,
    gpu_vendor: str = "",
) -> list[EnvIssue]:
    """Return precise issues for a combined global and per-game environment."""
    if renderer not in VALID_RENDERERS:
        raise ValueError(f"unsupported renderer: {renderer!r}")
    collector = _IssueCollector()
    by_key: dict[str, list[EnvEntry]] = defaultdict(list)
    for entry in entries:
        by_key[entry.key].append(entry)
        _validate_entry(entry, renderer, gpu_vendor, collector)
    _validate_duplicates(by_key, collector)
    active = {
        key: matching[-1]
        for key, matching in by_key.items()
        if _is_enabled(matching[-1].value)
    }
    _validate_active_conflicts(active, collector)
    return collector.issues
