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
    D7VK_ONLY,
    DXVK_ONLY,
    KNOWN_NAMES,
    MANAGED_GPU_NAMES,
    NVIDIA_ONLY,
    RETIRED,
    SAREK_ONLY,
    SHARED_DXGI,
    VKD3D_ONLY,
    WINED3D_ONLY,
)


CONFLICT: Literal["conflict"] = "conflict"
UNKNOWN: Literal["unknown"] = "unknown"
Severity = Literal["conflict", "unknown"]
EnvSource = Literal["global", "game"]
Renderer = Literal[
    "", "d7vk", "dxwrapper", "d3d8", "d3d9", "opengl", "dxvk",
    "vkd3d", "vulkan",
]
VALID_RENDERERS = frozenset({
    "", "d7vk", "dxwrapper", "d3d8", "d3d9", "opengl", "dxvk",
    "vkd3d", "vulkan",
})
VALID_SOURCES = frozenset({"global", "game"})
VALID_SEVERITIES = frozenset({CONFLICT, UNKNOWN})
SMOOTH_MOTION_KEYS = frozenset({
    "NVPRESENT_ENABLE_SMOOTH_MOTION", "NVPRESENT_QUEUE_FAMILY",
})
SMOOTH_MOTION_RENDERERS = frozenset({"dxvk", "vkd3d", "vulkan"})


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


@dataclass(frozen=True)
class EnvParseResult:
    entries: tuple[EnvEntry, ...]
    issues: tuple[EnvIssue, ...]


FALSE_VALUES = frozenset({"", "0", "false", "no", "off", "disable", "disabled", "none", "never", "stock"})


def parse_environment(text: str, source: EnvSource) -> EnvParseResult:
    """Parse Steam-style assignments without turning missing options into zero."""
    entries: list[EnvEntry] = []
    issues: list[EnvIssue] = []
    for token in (text or "").split():
        if token == "%command%":
            continue
        key, separator, value = token.partition("=")
        entry = EnvEntry(key.strip() or token, value.strip(), source)
        if not separator or not key.strip():
            issues.append(EnvIssue(
                CONFLICT,
                "Invalid assignment",
                entry,
                f"{token!r} is not a KEY=VALUE assignment and will not be saved.",
            ))
            continue
        entries.append(entry)
    return EnvParseResult(tuple(entries), tuple(issues))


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
        "d3d8": "DirectX 8 through DXVK",
        "d7vk": "DirectX 3 through 7 through D7VK",
        "dxwrapper": "DirectX 1 through 7 through dxwrapper and DXVK",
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
    dxvk_renderers = {"d7vk", "dxwrapper", "d3d8", "d3d9", "dxvk"}
    if key == "PROTON_DXVK_D3D8":
        # It has a rule of its own that says something more specific. Letting
        # the family rule run as well reported one setting twice, with two
        # different reasons, which no deduplication can collapse.
        return
    if key == "PROTON_DXVK_SAREK" and renderer not in dxvk_renderers:
        collector.add(
            entry,
            CONFLICT,
            "Sarek renderer mismatch",
            f"PROTON_DXVK_SAREK only replaces the DXVK and D7VK libraries for DirectX 3 through 11. It does not replace {_renderer_name(renderer)}, so it cannot affect this game.",
        )
        return
    family_rules = (
        (DXVK_ONLY, dxvk_renderers, f"{key} is read by DXVK, but this game is set to {target}. It will not control the selected renderer."),
        (D7VK_ONLY, {"d7vk"}, f"{key} is read by D7VK, but this game is set to {target}. It will not control the selected renderer."),
        (VKD3D_ONLY, {"vkd3d"}, f"{key} is read by VKD3D, but this game is set to {target}. It will not control the selected renderer."),
        (SHARED_DXGI, {"dxvk", "vkd3d"}, f"{key} belongs to the DXVK DXGI layer used by DirectX 10 through 12. This game is set to {target}, so the selected renderer will not read it."),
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
    if key == "PROTON_DXVK_D3D8" and renderer != "d3d8":
        collector.add(entry, CONFLICT, "Renderer mismatch", f"PROTON_DXVK_D3D8 selects DXVK's Direct3D 8 frontend, but this game is set to {target}.")
    if key.startswith("LOW_LATENCY_LAYER"):
        if renderer != "vulkan" and _is_enabled(entry.value):
            collector.add(entry, CONFLICT, "Renderer mismatch", f"{key} is intended for native Vulkan games. This game is set to {target}, which has its own renderer-specific pacing path.")
        return
    if key.startswith("DXVK_NVAPI_") and key != "DXVK_NVAPI_VKREFLEX" and renderer not in {"d3d9", "dxvk", "vkd3d"}:
        collector.add(entry, CONFLICT, "Renderer mismatch", f"{key} is part of DXVK-NVAPI for DirectX games, but this game is set to {target}.")
    if key == "DXVK_NVAPI_VKREFLEX" and renderer not in {"d3d9", "dxvk", "vkd3d", "vulkan"}:
        collector.add(entry, CONFLICT, "Renderer mismatch", f"DXVK_NVAPI_VKREFLEX provides the NVIDIA Vulkan Reflex layer, but this game is set to {target}.")
    if key in SMOOTH_MOTION_KEYS and renderer not in SMOOTH_MOTION_RENDERERS:
        collector.add(
            entry,
            CONFLICT,
            "Smooth Motion renderer requirement",
            f"{key} supports 64-bit DirectX 11, DirectX 12, and Vulkan games. This game is set to {target}.",
        )
    if key == "PROTON_FRAME_RATE" and renderer not in {"d3d9", "dxvk", "vkd3d"}:
        collector.add(entry, CONFLICT, "Renderer mismatch", f"PROTON_FRAME_RATE is converted into a DirectX frame cap by protonfixes, but this game is set to {target}.")
    if key in SAREK_ONLY and renderer not in {"d7vk", "dxwrapper", "d3d8", "d3d9", "dxvk"}:
        collector.add(entry, CONFLICT, "Sarek renderer mismatch", f"{key} is implemented only by DXVK Sarek, but this game is set to {target}.")
    _validate_dxvk_config_renderer(entry, renderer, target, collector)


def _validate_dxvk_config_renderer(
    entry: EnvEntry,
    renderer: Renderer,
    target: str,
    collector: _IssueCollector,
) -> None:
    if entry.key != "DXVK_CONFIG":
        return
    config = entry.value.lower()
    config_families = (
        ("ddraw.", {"d7vk"}, "DirectDraw and Direct3D 3-7 through D7VK"),
        ("d3d8.", {"d3d8"}, "the DXVK Direct3D 8 frontend"),
        ("d3d9.", {"d7vk", "dxwrapper", "d3d8", "d3d9"}, "the DXVK D3D9 backend"),
        ("dxgi.", {"dxvk", "vkd3d"}, "the DXGI backend for DirectX 10-12"),
    )
    for prefix, allowed, family in config_families:
        if prefix in config and renderer not in allowed:
            collector.add(
                entry,
                CONFLICT,
                "Renderer mismatch",
                f"DXVK_CONFIG contains a {prefix} option for {family}, but "
                f"this game is set to {target}.",
            )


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
    value = entry.value.strip()
    if any(character.isspace() for character in entry.value):
        collector.add(entry, CONFLICT, "Invalid value", "WinSteam stores launch variables as space-separated KEY=VALUE assignments. Remove spaces from this value, including spaces around commas or equals signs.")
    _validate_log_value(entry, value, collector)
    _validate_fsr_value(entry, value, collector)
    _validate_renderer_config_value(entry, collector)
    _validate_pacing_value(entry, collector)


def _validate_renderer_config_value(
    entry: EnvEntry,
    collector: _IssueCollector,
) -> None:
    if entry.key == "DXVK_CONFIG":
        _validate_dxvk_config(entry, collector)
    if entry.key == "WINE_D3D_CONFIG":
        _validate_wined3d_config(entry, collector)


def _validate_pacing_value(
    entry: EnvEntry,
    collector: _IssueCollector,
) -> None:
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
    if entry.key == "VKD3D_SWAPCHAIN_LATENCY_FRAMES":
        try:
            valid_frames = 1 <= int(entry.value) <= 16
        except ValueError:
            valid_frames = False
        if not valid_frames:
            collector.add(entry, CONFLICT, "Invalid value", "VKD3D_SWAPCHAIN_LATENCY_FRAMES must be a whole number from 1 through 16.")
    if entry.key.startswith("LOW_LATENCY_LAYER_") and entry.value.strip() not in {"0", "1"}:
        collector.add(entry, CONFLICT, "Invalid value", f"{entry.key} needs 0 or 1.")
    if entry.key in SMOOTH_MOTION_KEYS and entry.value.strip() not in {"0", "1"}:
        collector.add(entry, CONFLICT, "Invalid value", f"{entry.key} needs 0 or 1.")
    if entry.key in SAREK_ONLY and entry.value.strip() not in {"0", "1"}:
        collector.add(entry, CONFLICT, "Invalid value", f"{entry.key} needs 0 or 1.")


def _validate_log_value(
    entry: EnvEntry,
    value: str,
    collector: _IssueCollector,
) -> None:
    log_levels = {
        "DXVK_LOG_LEVEL", "D7VK_LOG_LEVEL", "DXVK_NVAPI_LOG_LEVEL",
        "NVPRESENT_LOG_LEVEL",
    }
    if entry.key in log_levels and value.lower() not in {
        "trace", "debug", "info", "warn", "error", "none",
    }:
        collector.add(entry, CONFLICT, "Invalid value", f"{entry.key} needs trace, debug, info, warn, error, or none.")
    if entry.key in {"VKD3D_DEBUG", "VKD3D_SHADER_DEBUG"} and value.lower() not in {
        "none", "err", "info", "fixme", "warn", "trace",
    }:
        collector.add(entry, CONFLICT, "Invalid value", f"{entry.key} needs none, err, info, fixme, warn, or trace.")
    if entry.key == "DXVK_WSI_DRIVER" and value not in {
        "Win32", "SDL2", "SDL3", "GLFW",
    }:
        collector.add(entry, CONFLICT, "Invalid value", "DXVK_WSI_DRIVER is case-sensitive and needs Win32, SDL2, SDL3, or GLFW. Wine normally uses Win32.")


def _validate_fsr_value(
    entry: EnvEntry,
    value: str,
    collector: _IssueCollector,
) -> None:
    if entry.key == "WINE_FULLSCREEN_FSR" and value.lower() not in {"0", "1", "lite"}:
        collector.add(entry, CONFLICT, "Invalid value", "WINE_FULLSCREEN_FSR needs 0, 1, or lite.")
    if entry.key == "WINE_FULLSCREEN_FSR_MODE" and value.lower() not in {
        "0", "ultra", "quality", "balanced", "performance",
    }:
        collector.add(entry, CONFLICT, "Invalid value", "WINE_FULLSCREEN_FSR_MODE needs 0, ultra, quality, balanced, or performance.")
    if entry.key == "WINE_FULLSCREEN_FSR_CUSTOM_MODE":
        if not re.fullmatch(r"[1-9][0-9]*[xX][1-9][0-9]*", value):
            collector.add(entry, CONFLICT, "Invalid value", "Use WIDTHxHEIGHT with positive whole numbers, such as 2880x2160.")
    if entry.key == "WINE_FULLSCREEN_FSR_STRENGTH":
        try:
            valid_strength = 0 <= int(value) <= 10
        except ValueError:
            valid_strength = False
        if not valid_strength:
            collector.add(entry, CONFLICT, "Invalid value", "WINE_FULLSCREEN_FSR_STRENGTH needs a whole number from 0 through 10.")


def _validate_dxvk_config(entry: EnvEntry, collector: _IssueCollector) -> None:
    options = [
        option.strip() for option in re.split(r"[;,]", entry.value)
        if option.strip()
    ]
    for option in options:
        name, separator, value = option.partition("=")
        if not separator or not name.strip() or not value.strip():
            collector.add(entry, CONFLICT, "Invalid value", f"DXVK_CONFIG option {option!r} needs the form name=value.")
            continue
        name = name.strip()
        value = value.strip()
        if name in {"d3d9.maxFrameRate", "dxgi.maxFrameRate"}:
            try:
                valid_rate = math.isfinite(float(value)) and float(value) >= 0
            except ValueError:
                valid_rate = False
            if not valid_rate:
                collector.add(entry, CONFLICT, "Invalid value", f"{name} needs a non-negative frame rate. A value of 0 disables its limiter.")
        if name == "ddraw.emulateFSAA" and value.lower() not in {"false", "true", "forced"}:
            collector.add(entry, CONFLICT, "Invalid value", "ddraw.emulateFSAA needs False, True, or Forced.")


def _validate_wined3d_config(
    entry: EnvEntry,
    collector: _IssueCollector,
) -> None:
    dword_names = {
        "csmt", "MaxVersionGL", "MultisampleTextures", "SampleCount",
        "strict_shader_math", "MaxShaderModelVS", "MaxShaderModelHS",
        "MaxShaderModelDS", "MaxShaderModelGS", "MaxShaderModelPS",
        "MaxShaderModelCS", "cb_access_map_w", "ffp_hlsl",
    }
    known_names = dword_names | {
        "shader_backend", "VideoPciDeviceID", "VideoPciVendorID",
        "VideoMemorySize", "WineLogo", "CheckFloatConstants", "renderer",
    }
    options = [
        option.strip() for option in re.split(r"[;,]", entry.value)
        if option.strip()
    ]
    for option in options:
        name, separator, value = option.partition("=")
        name = name.strip()
        value = value.strip()
        if not separator or not name or not value:
            collector.add(entry, CONFLICT, "Invalid value", f"WINE_D3D_CONFIG option {option!r} needs the form name=value.")
            continue
        if name not in known_names:
            collector.add(entry, CONFLICT, "Invalid value", f"The installed WineD3D does not recognize the WINE_D3D_CONFIG option {name!r}.")
            continue
        _validate_wined3d_option(entry, name, value, dword_names, collector)


def _validate_wined3d_option(
    entry: EnvEntry,
    name: str,
    value: str,
    dword_names: set[str],
    collector: _IssueCollector,
) -> None:
    if name in dword_names:
        # A DWORD, so it cannot be negative: the registry has no way to store
        # one, and WineD3D reads whatever it finds as unsigned.
        number = _parse_integer(value)
        if number is None or number < 0:
            collector.add(entry, CONFLICT, "Invalid value", f"{name} needs a whole number of zero or more, optionally written in hexadecimal as 0xNN.")
        return
    if name in {"VideoPciDeviceID", "VideoPciVendorID"}:
        _validate_wined3d_pci_id(entry, name, value, collector)
        return
    if name == "VideoMemorySize":
        _validate_wined3d_memory(entry, value, collector)
        return
    _validate_wined3d_enum(entry, name, value, collector)


def _validate_wined3d_pci_id(
    entry: EnvEntry,
    name: str,
    value: str,
    collector: _IssueCollector,
) -> None:
    identifier = _parse_integer(value)
    if identifier is None or not 0 <= identifier <= 0xffff:
        collector.add(entry, CONFLICT, "Invalid value", f"{name} needs a PCI ID from 0 through 0xffff.")


def _validate_wined3d_memory(
    entry: EnvEntry,
    value: str,
    collector: _IssueCollector,
) -> None:
    # Parsed the way every other number in this file is, so that 0x400 is a
    # number here as much as it is in VideoPciDeviceID.
    memory = _parse_integer(value)
    if memory is None or memory <= 0:
        collector.add(entry, CONFLICT, "Invalid value", "VideoMemorySize needs a positive whole number of MiB.")


def _validate_wined3d_enum(
    entry: EnvEntry,
    name: str,
    value: str,
    collector: _IssueCollector,
) -> None:
    rules = {
        "shader_backend": (
            value.lower(),
            {"glsl", "glsl-vkd3d"},
            "shader_backend needs glsl or glsl-vkd3d.",
        ),
        "renderer": (
            value,
            {"vulkan", "gl", "gdi", "no3d"},
            "renderer needs vulkan, gl, gdi, or no3d.",
        ),
        "CheckFloatConstants": (
            value,
            {"enabled"},
            "CheckFloatConstants only recognizes the case-sensitive value enabled.",
        ),
    }
    rule = rules.get(name)
    if rule and rule[0] not in rule[1]:
        collector.add(entry, CONFLICT, "Invalid value", rule[2])


def _parse_integer(value: str) -> int | None:
    try:
        return int(value, 0)
    except ValueError:
        return None


def _validate_entry(
    entry: EnvEntry,
    renderer: Renderer,
    gpu_vendor: str,
    collector: _IssueCollector,
) -> None:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", entry.key):
        collector.add(
            entry,
            CONFLICT,
            "Invalid assignment",
            "Environment variable names may contain letters, numbers, and underscores, and they cannot start with a number.",
        )
        return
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
    game_bitness: int | None,
) -> None:
    smooth = active.get("NVPRESENT_ENABLE_SMOOTH_MOTION")
    queue_family = active.get("NVPRESENT_QUEUE_FAMILY")
    if smooth:
        collector.add(
            smooth,
            CONFLICT,
            "Smooth Motion guidance",
            "Smooth Motion is intended for games without native DLSS Frame Generation. Do not use both at once because that can reduce performance and create visual artifacts. If the game provides DLSS Frame Generation, enable it in the game's settings instead. A non-DirectX 12 title may also need PROTON_DLSS_UPGRADE=1. Smooth Motion requires a 64-bit DirectX 11, DirectX 12, or Vulkan game. DXVK and VKD3D are supported.",
        )
        if game_bitness == 32:
            collector.add(
                smooth,
                CONFLICT,
                "Smooth Motion architecture",
                "WinSteam detected a 32-bit game executable. NVIDIA Smooth Motion supports only 64-bit applications, so it will not work for this game.",
            )
    if smooth and not queue_family:
        collector.add(
            smooth,
            CONFLICT,
            "Smooth Motion overlay setup",
            "NVPRESENT_QUEUE_FAMILY=1 improves Smooth Motion compatibility with third-party overlays by presenting from a graphics queue. You should probably enable both options at the same time.",
        )
    if queue_family and not smooth:
        collector.add(
            queue_family,
            CONFLICT,
            "Smooth Motion overlay setup",
            "NVPRESENT_QUEUE_FAMILY only changes how NvPresent submits frames. Enable NVPRESENT_ENABLE_SMOOTH_MOTION=1 as well or remove the queue option. You should probably enable both options at the same time.",
        )
    dlss_fg = next(
        (entry for key, entry in active.items() if "DLSS_FG_OVERRIDE" in key),
        None,
    )
    if smooth and dlss_fg:
        reason = "NVIDIA Smooth Motion and native DLSS Frame Generation should not run together. This combination can lower performance and create visual artifacts. Turn off Smooth Motion and enable DLSS Frame Generation in the game's settings instead."
        collector.add(smooth, CONFLICT, "Frame generation conflict", reason)
        collector.add(dlss_fg, CONFLICT, "Frame generation conflict", reason)

    for blocker, reason in (
        ("PROTON_DISABLE_NVAPI", "turns off the NVAPI path required by"),
        ("PROTON_HIDE_NVIDIA_GPU", "reports the GPU as AMD while this option needs"),
    ):
        blocked = active.get(blocker)
        if not blocked:
            continue
        for key, feature in active.items():
            if key == blocker or not _needs_nvapi(key):
                continue
            if blocker == "PROTON_DISABLE_NVAPI" and key == "PROTON_FORCE_NVAPI":
                # Already reported as a plain pair of opposite switches.
                continue
            detail = f"{blocker} {reason} {key}. Remove one of these incompatible settings."
            collector.add(blocked, CONFLICT, "NVAPI conflict", detail)
            collector.add(feature, CONFLICT, "NVAPI conflict", detail)
            break


def _needs_nvapi(key: str) -> bool:
    """Whether a variable needs the NVAPI path to be there at all.

    PROTON_FORCE_NVAPI belongs here as much as any DLSS option does. Left out,
    hiding the NVIDIA GPU alongside it produced no warning, while the sibling
    Sarek rule flagged the same pairing.
    """
    return (
        key in {"DXVK_ENABLE_NVAPI", "PROTON_FORCE_NVAPI"}
        or key.startswith("DXVK_NVAPI_")
        or key.startswith("PROTON_DLSS_")
        or "DLSS_" in key
        or key in NVIDIA_ONLY
    )


def _validate_sarek_conflicts(
    active: dict[str, EnvEntry],
    collector: _IssueCollector,
) -> None:
    sarek = active.get("PROTON_DXVK_SAREK")
    if not sarek:
        for key in SAREK_ONLY:
            entry = active.get(key)
            if entry:
                collector.add(
                    entry,
                    CONFLICT,
                    "Missing Sarek",
                    f"{key} is implemented only by DXVK Sarek. Add PROTON_DXVK_SAREK=1 or remove this option.",
                )
        return

    nvapi_entries = [
        entry for key, entry in active.items() if _is_sarek_nvapi_option(key)
    ]
    if nvapi_entries:
        reason = "The installed Proton build disables DXVK-NVAPI when PROTON_DXVK_SAREK is active. NVAPI, DLSS, and Reflex options cannot work on this path. Remove the NVAPI feature or turn off Sarek."
        collector.add(sarek, CONFLICT, "Sarek NVAPI conflict", reason)
        for entry in nvapi_entries:
            collector.add(entry, CONFLICT, "Sarek NVAPI conflict", reason)

    legacy_async = active.get("DXVK_ASYNC")
    if legacy_async:
        reason = "DXVK_ASYNC does not control Sarek's dyasync compiler. Sarek enables dyasync by default and DXVK_DISABLE_DYASYNC=1 is its supported off switch. Remove DXVK_ASYNC."
        collector.add(sarek, CONFLICT, "Sarek compilation conflict", reason)
        collector.add(legacy_async, CONFLICT, "Sarek compilation conflict", reason)

    frame_pace = active.get("DXVK_FRAME_PACE")
    if frame_pace and frame_pace.value.startswith("low-latency-vrr-"):
        reason = "DXVK Sarek does not implement the VRR-aware frame pacing mode. Use low-latency, min-latency, or max-frame-latency with Sarek."
        collector.add(sarek, CONFLICT, "Sarek pacing limitation", reason)
        collector.add(frame_pace, CONFLICT, "Sarek pacing limitation", reason)

    config = active.get("DXVK_CONFIG")
    if not config:
        return
    limitations = _sarek_d7vk_limitations(config.value)
    if limitations:
        feature_list = " and ".join(limitations)
        reason = f"The Sarek D7VK build does not support {feature_list}. Use ddraw.emulateFSAA=Forced for forced antialiasing, or use standard D7VK on a Vulkan 1.4 capable GPU."
        collector.add(sarek, CONFLICT, "Sarek D7VK limitation", reason)
        collector.add(config, CONFLICT, "Sarek D7VK limitation", reason)


def _is_sarek_nvapi_option(key: str) -> bool:
    return (
        key in {"DXVK_ENABLE_NVAPI", "PROTON_FORCE_NVAPI"}
        or key.startswith("DXVK_NVAPI_")
        or key.startswith("PROTON_DLSS_")
        or "DLSS_" in key
    )


def _sarek_d7vk_limitations(config: str) -> list[str]:
    limitations = []
    for option in re.split(r"[;,]", config):
        name, separator, value = option.partition("=")
        if not separator:
            continue
        name = name.strip()
        value = value.strip().lower()
        if name == "ddraw.emulateFSAA" and value == "true":
            limitations.append("application-controlled FSAA")
        if name == "ddraw.supportR3G3B2" and value in {"1", "true"}:
            limitations.append("R3G3B2 8-bit surfaces")
    return limitations


def _validate_prerequisites(
    active: dict[str, EnvEntry],
    collector: _IssueCollector,
) -> None:
    prerequisites = (
        ("VKD3D_LOW_LATENCY_OFFSET", "PROTON_VKD3D_LOWLATENCY", "VKD3D_LOW_LATENCY_OFFSET exists only in the low-latency VKD3D fork. Add PROTON_VKD3D_LOWLATENCY=1 or remove the offset."),
        ("LOW_LATENCY_LAYER_REFLEX", "LOW_LATENCY_LAYER", "LOW_LATENCY_LAYER_REFLEX only changes an enabled low latency Vulkan layer. Add LOW_LATENCY_LAYER=1 or remove the Reflex option."),
        ("LOW_LATENCY_LAYER_FORCE_DECOUPLED", "LOW_LATENCY_LAYER", "LOW_LATENCY_LAYER_FORCE_DECOUPLED only changes an enabled low latency Vulkan layer. Add LOW_LATENCY_LAYER=1 or remove the debugging option."),
        ("LOW_LATENCY_LAYER_SPOOF_NVIDIA", "LOW_LATENCY_LAYER", "LOW_LATENCY_LAYER_SPOOF_NVIDIA only changes an enabled low latency Vulkan layer. Add LOW_LATENCY_LAYER=1 or remove the GPU spoofing option."),
        ("PROTON_MLFG_UPGRADE", "PROTON_FSR4_UPGRADE", "PROTON_MLFG_UPGRADE requires the FSR4 upgrade path. Add PROTON_FSR4_UPGRADE or remove MLFG."),
        ("PROTON_OPTISCALER_CONFIG", "PROTON_USE_OPTISCALER", "PROTON_OPTISCALER_CONFIG is only used when PROTON_USE_OPTISCALER is enabled."),
        ("PROTON_OPTISCALER_NAME", "PROTON_USE_OPTISCALER", "PROTON_OPTISCALER_NAME is only used when PROTON_USE_OPTISCALER is enabled."),
        ("WINE_FULLSCREEN_FSR_CUSTOM_MODE", "WINE_FULLSCREEN_FSR", "The custom virtual resolution is only added when WINE_FULLSCREEN_FSR is enabled."),
        ("WINE_FULLSCREEN_FSR_MODE", "WINE_FULLSCREEN_FSR", "The FSR quality mode is only read when WINE_FULLSCREEN_FSR is enabled."),
        ("WINE_FULLSCREEN_FSR_STRENGTH", "WINE_FULLSCREEN_FSR", "The FSR sharpening strength is only read when WINE_FULLSCREEN_FSR is enabled."),
    )
    for dependent, requirement, reason in prerequisites:
        if dependent in active and requirement not in active:
            collector.add(active[dependent], CONFLICT, "Missing prerequisite", reason)

    frame_pace = active.get("DXVK_FRAME_PACE")
    if frame_pace and not {
        "PROTON_DXVK_LOWLATENCY", "PROTON_DXVK_SAREK",
    }.intersection(active):
        collector.add(frame_pace, CONFLICT, "Missing prerequisite", "DXVK_FRAME_PACE is implemented by the low latency DXVK and Sarek builds. Add PROTON_DXVK_LOWLATENCY=1 or PROTON_DXVK_SAREK=1, or remove this pacing option.")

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


def _validate_sync_conflicts(
    active: dict[str, EnvEntry],
    collector: _IssueCollector,
) -> None:
    """The PROTON_NO_* switches and their wine aliases are one setting each.

    Written with opposite intent they do not both apply: Proton sets its own
    value last, so the wine variable is discarded without a word.
    """
    pairs = (
        ("PROTON_NO_ESYNC", "WINEESYNC", "esync"),
        ("PROTON_NO_FSYNC", "WINEFSYNC", "fsync"),
        ("PROTON_NO_NTSYNC", "WINENTSYNC", "ntsync"),
    )
    for disable_key, enable_key, name in pairs:
        disable = active.get(disable_key)
        enable = active.get(enable_key)
        if not disable or not enable:
            continue
        # They agree when one turns the primitive off and the other does not
        # ask for it, so only opposite intents are worth saying anything about.
        if _is_enabled(disable.value) != _is_enabled(enable.value):
            continue
        reason = (
            f"{disable_key} and {enable_key} are the same {name} switch with "
            f"opposite meanings, and they are set to opposite intents here. "
            f"Proton applies {disable_key} last, so {enable_key} is discarded. "
            "Keep only one of them."
        )
        collector.add(disable, CONFLICT, "Sync primitive conflict", reason)
        collector.add(enable, CONFLICT, "Sync primitive conflict", reason)


def _validate_active_conflicts(
    active: dict[str, EnvEntry],
    collector: _IssueCollector,
    game_bitness: int | None,
) -> None:
    groups = (
        (("DXVK_HDR", "DXVK_NO_HDR"), "HDR conflict", "DXVK_HDR enables HDR while DXVK_NO_HDR disables it. Keep only the setting that matches the result you want."),
        (("PROTON_DISABLE_NVAPI", "PROTON_FORCE_NVAPI"), "NVAPI conflict", "PROTON_DISABLE_NVAPI disables NVAPI while PROTON_FORCE_NVAPI forces it on. These settings request opposite behavior."),
        (("PROTON_USE_WINED3D", "PROTON_DXVK_LOWLATENCY"), "Renderer conflict", "PROTON_USE_WINED3D replaces DXVK with WineD3D, while PROTON_DXVK_LOWLATENCY selects a DXVK build. Only one renderer can handle the game."),
        (("PROTON_USE_WINED3D", "PROTON_DXVK_SAREK"), "Renderer conflict", "PROTON_USE_WINED3D replaces DXVK with WineD3D, while PROTON_DXVK_SAREK selects the Sarek DXVK build. Only one renderer can handle the game."),
        (("PROTON_USE_WINED3D", "PROTON_VKD3D_LOWLATENCY"), "Renderer conflict", "PROTON_USE_WINED3D selects WineD3D while PROTON_VKD3D_LOWLATENCY selects a VKD3D build. Only one renderer can handle the game."),
        (("PROTON_DXVK_SAREK", "PROTON_DXVK_LOWLATENCY"), "DXVK build conflict", "PROTON_DXVK_SAREK and PROTON_DXVK_LOWLATENCY select different DXVK builds for the same DLLs. Choose the build this game needs."),
        (("PROTON_DXVK_LOWLATENCY", "PROTON_VKD3D_LOWLATENCY", "LOW_LATENCY_LAYER"), "Low latency renderer conflict", "These options select low-latency paths for different renderers. Keep the option for this game's selected renderer so one Steam session does not install or enable unrelated pacing paths."),
        (("DXVK_FRAME_RATE", "VKD3D_FRAME_RATE", "PROTON_FRAME_RATE"), "Frame limiter conflict", "These variables are different frame-cap inputs. The installed protonfixes code gives DXVK_FRAME_RATE first priority, then VKD3D_FRAME_RATE, then PROTON_FRAME_RATE. Keep only the cap for the selected renderer."),
        (("WINE_ENABLE_HARDWARE_SCHEDULING", "WINE_DISABLE_HARDWARE_SCHEDULING"), "Hardware scheduling conflict", "One variable enables hardware scheduling while the other disables it. Keep only the behavior this game needs."),
        (("PROTON_ENABLE_HIDRAW", "PROTON_DISABLE_HIDRAW"), "Controller input conflict", "One variable enables raw HID while the other disables it. Keep only the behavior this game needs."),
    )
    for keys, category, reason in groups:
        collector.conflict_group(active, keys, category, reason)
    _validate_sync_conflicts(active, collector)
    _validate_nvapi_conflicts(active, collector, game_bitness)
    _validate_sarek_conflicts(active, collector)
    _validate_prerequisites(active, collector)
    _validate_frame_limiter_conflict(active, collector)
    _validate_fullscreen_hack_conflicts(active, collector)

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


def _validate_fullscreen_hack_conflicts(
    active: dict[str, EnvEntry],
    collector: _IssueCollector,
) -> None:
    disabled = active.get("WINE_DISABLE_FULLSCREEN_HACK")
    if not disabled:
        return
    dependents = [
        active[key] for key in (
            "WINE_FULLSCREEN_FSR",
            "WINE_FULLSCREEN_INTEGER_SCALING",
            "WINE_CENTER_DISPLAY_MODES",
        )
        if key in active
    ]
    if not dependents:
        return
    names = ", ".join(entry.key for entry in dependents)
    reason = (
        "WINE_DISABLE_FULLSCREEN_HACK turns off Wine's virtual fullscreen "
        f"path, but {names} configures that path. Keep the fullscreen hack "
        "enabled or remove the dependent setting."
    )
    collector.add(
        disabled, CONFLICT, "Fullscreen handling conflict", reason
    )
    for entry in dependents:
        collector.add(
            entry, CONFLICT, "Fullscreen handling conflict", reason
        )


def _validate_nvapi_gpu(
    active: dict[str, EnvEntry],
    collector: _IssueCollector,
    gpu_vendor: str,
) -> None:
    """Turning NVAPI on for a GPU that is not NVIDIA.

    Not an outright mistake: DXVK-NVAPI can be pointed at another driver with
    DXVK_NVAPI_ALLOW_OTHER_DRIVERS, and that variable is what tells a
    deliberate choice apart from a setting copied off an NVIDIA machine. So
    the warning is raised only when nothing here asks for that.
    """
    vendor = gpu_vendor.lower()
    if vendor in ("", "nvidia"):
        return
    if active.get("DXVK_NVAPI_ALLOW_OTHER_DRIVERS"):
        return
    for key in ("DXVK_ENABLE_NVAPI", "PROTON_FORCE_NVAPI"):
        entry = active.get(key)
        if entry:
            collector.add(
                entry,
                CONFLICT,
                "GPU requirement",
                f"{key} turns on the NVIDIA NVAPI path, but the selected game "
                f"GPU is {vendor.upper()}. Add "
                "DXVK_NVAPI_ALLOW_OTHER_DRIVERS=1 if this driver is meant to "
                "answer for it, or remove this option.",
            )


def validate_environment(
    entries: Sequence[EnvEntry],
    renderer: Renderer,
    gpu_vendor: str = "",
    game_bitness: int | None = None,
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
    _validate_nvapi_gpu(active, collector, gpu_vendor)
    _validate_active_conflicts(active, collector, game_bitness)
    return collector.issues
