"""Validate game environment settings against the installed Wineland stack.

The catalogue is based on the installed proton-salkim launcher and the modules
it imports, its DXVK and vkd3d binaries, and the Wine-Wineland source used by
WinSteam.  A name being known does not mean it is useful for every renderer or
GPU.
"""

from collections import defaultdict
from dataclasses import dataclass, field
import math
import re
from typing import Literal, Sequence, get_args
from collections.abc import Callable, Container, Iterable, Mapping

from pathlib import Path

from winsteam.env import env
from winsteam.flatpak import SandboxEnvironment
from winsteam.game_env.options import ALL_RENDERERS, OPTION_BY_KEY
from winsteam.renderer.options import Renderer as RendererName
from winsteam.severity import CONFLICT, UNKNOWN, Severity, VALID_SEVERITIES
from winsteam.game_env.catalog import (
    AMD_ONLY,
    APP_MANAGED_NAMES,
    D7VK_ONLY,
    D7VK_UNSUPPORTED,
    DEFAULT_VALUES,
    DXVK_ONLY,
    KNOWN_NAMES,
    MANAGED_GPU_NAMES,
    NATIVE_STEAM_INERT,
    NVIDIA_ONLY,
    RDNA4_ONLY,
    RENDERER_MANAGED_NAMES,
    RETIRED,
    SAREK_ONLY,
    SAREK_UNSUPPORTED,
    SHADER_CACHE_NAMES,
    SHARED_DXGI,
    VERSIONED_UPGRADES,
    VKD3D_ONLY,
    WINED3D_ONLY,
)


EnvSource = Literal["global", "game", "sandbox"]
# Validation also accepts "no renderer selected", which the shared
# vocabulary deliberately does not contain.
Renderer = RendererName | Literal[""]
VALID_RENDERERS = ALL_RENDERERS | {""}
VALID_SOURCES = frozenset(get_args(EnvSource))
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
class GameGpu:
    """What the GPU profile does for the game GPU that is selected.

    exports  the variables WinSteam sets for that GPU
    agrees   whether a value the sandbox sets for a GPU variable still leaves
             the game on that GPU

    The sandbox check needs both to tell an override that beats the choice
    from one that says the same thing. Without them it would report every GPU
    variable in the user's Flatpak overrides, so a game set to the very card
    the overrides pin would raise "Environment settings need attention" at
    every Play (seen for five pins that all named the selected card).
    The launcher fills this in from winsteam.gpu; nothing here asks the
    machine.
    """

    exports: Mapping[str, str] = field(default_factory=dict)
    agrees: Callable[[str, str], bool] = lambda _key, _value: False
    # A GPU profile script (WINSTEAM_GPU_TOOL) rewrites the overrides' GPU
    # variables for each game at launch, so what they hold when the window
    # looks says nothing about this game: the two GPU findings below are
    # off. The other sandbox findings stand.
    scripted: bool = False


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


def serialize_environment_entries(entries: Sequence[EnvEntry]) -> str:
    """Serialize ordered entries without collapsing conflicting assignments."""
    return " ".join(f"{entry.key}={entry.value}" for entry in entries)


def effective_environment_values(entries: Sequence[EnvEntry]) -> dict[str, str]:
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
    # FALSE_VALUES deliberately includes the "never"/"stock" upgrade sentinels
    # that the renderer gating's environment_enabled does not treat as off.
    return value.strip().lower() not in FALSE_VALUES


def _source_name(entry: EnvEntry) -> str:
    if entry.source == "sandbox":
        return "the Flatpak sandbox"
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


@dataclass(frozen=True)
class _PolicyRule:
    """One fixed-message policy check keyed on an entry's name and value."""

    applies: "Callable[[EnvEntry], bool]"
    title: str
    message: str


def _named(*names: str) -> "Callable[[EnvEntry], bool]":
    keys = frozenset(names)
    return lambda entry: entry.key in keys


def _enabled(*names: str) -> "Callable[[EnvEntry], bool]":
    keys = frozenset(names)
    return lambda entry: entry.key in keys and _is_enabled(entry.value)


# Per-key message tables report the reason recorded for the offending name.
_POLICY_MESSAGE_TABLES = (
    (RETIRED, "Unsupported option"),
    (APP_MANAGED_NAMES, "Duplicate setting"),
    (NATIVE_STEAM_INERT, "No effect with the Windows Steam client"),
)

_POLICY_RULES = (
    _PolicyRule(
        _named(*MANAGED_GPU_NAMES),
        "GPU selection conflict",
        "WinSteam already selects the game GPU with the GPU profile above. A copy in ENV can select a second device or be overwritten when the Steam session starts. Remove it and use the GPU profile selector.",
    ),
    _PolicyRule(
        _enabled("WINE_DISABLE_VULKAN_OPWR"),
        "Window rendering conflict",
        "This disables other-process window rendering, which Wineland needs to keep launchers and the Steam interface visible. Remove this variable.",
    ),
    _PolicyRule(
        _enabled("PROTON_USE_SDL", "PROTON_PREFER_SDL"),
        "Controller input conflict",
        "This selects Wine's SDL2 controller path and disables hidraw. A Steam Input controller needs the hidraw and Steam virtual gamepad path, so this can remove controller features.",
    ),
    _PolicyRule(
        lambda entry: entry.key == "PROTON_ENABLE_HIDRAW" and entry.value.strip() == "1",
        "Controller input conflict",
        "A value of 1 enables raw HID for every device. Choose the controller in global Settings so WinSteam writes a scoped vendor and product ID instead.",
    ),
    _PolicyRule(
        _enabled("NODEVICE_SELECT"),
        "GPU selection conflict",
        "This turns off the Mesa device selection layer, which is how the GPU profile above picks the game GPU. Remove it and use the GPU profile selector.",
    ),
    _PolicyRule(
        _named("VK_IMPLICIT_LAYER_PATH", "VK_ADD_IMPLICIT_LAYER_PATH"),
        "Vulkan layer conflict",
        "Proton appends its own bundled layer directories to this variable. Replacing it here can hide the Reflex, vkBasalt and Pyroveil layers that the switches above turn on.",
    ),
)


def _validate_policy_rules(entry: EnvEntry, collector: _IssueCollector) -> None:
    for table, title in _POLICY_MESSAGE_TABLES:
        if entry.key in table:
            collector.add(entry, CONFLICT, title, table[entry.key])
    for rule in _POLICY_RULES:
        if rule.applies(entry):
            collector.add(entry, CONFLICT, rule.title, rule.message)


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


@dataclass(frozen=True)
class _RendererSpecialRule:
    """A renderer-scoped variable and the renderers that actually read it."""

    matches: "Callable[[str], bool]"
    allowed: "frozenset[str]"
    title: str
    reason: "Callable[[str, str], str]"


_RENDERER_SPECIAL_RULES = (
    _RendererSpecialRule(
        lambda key: key.startswith("DXVK_NVAPI_") and key != "DXVK_NVAPI_VKREFLEX",
        frozenset({"d3d9", "dxvk", "vkd3d"}),
        "Renderer mismatch",
        lambda key, target: f"{key} is part of DXVK-NVAPI for DirectX games, but this game is set to {target}.",
    ),
    _RendererSpecialRule(
        lambda key: key == "DXVK_NVAPI_VKREFLEX",
        frozenset({"d3d9", "dxvk", "vkd3d", "vulkan"}),
        "Renderer mismatch",
        lambda key, target: f"DXVK_NVAPI_VKREFLEX provides the NVIDIA Vulkan Reflex layer, but this game is set to {target}.",
    ),
    _RendererSpecialRule(
        lambda key: key in SMOOTH_MOTION_KEYS,
        SMOOTH_MOTION_RENDERERS,
        "Smooth Motion renderer requirement",
        lambda key, target: f"{key} supports 64-bit DirectX 11, DirectX 12, and Vulkan games. This game is set to {target}.",
    ),
    _RendererSpecialRule(
        lambda key: key == "PROTON_FRAME_RATE",
        frozenset({"d3d9", "dxvk", "vkd3d"}),
        "Renderer mismatch",
        lambda key, target: f"PROTON_FRAME_RATE is converted into a DirectX frame cap by protonfixes, but this game is set to {target}.",
    ),
    _RendererSpecialRule(
        lambda key: key in SAREK_ONLY,
        frozenset({"d7vk", "dxwrapper", "d3d8", "d3d9", "dxvk"}),
        "Sarek renderer mismatch",
        lambda key, target: f"{key} is implemented only by DXVK Sarek, but this game is set to {target}.",
    ),
)


def _validate_renderer_special(
    entry: EnvEntry,
    renderer: Renderer,
    collector: _IssueCollector,
) -> None:
    target = _renderer_name(renderer)
    key = entry.key
    if key == "PROTON_DXVK_D3D8" and renderer != "d3d8":
        collector.add(entry, CONFLICT, "Renderer mismatch", f"PROTON_DXVK_D3D8 selects DXVK's Direct3D 8 frontend, but this game is set to {target}.")
    managed = RENDERER_MANAGED_NAMES.get(key)
    if managed and renderer == managed[0]:
        collector.add(
            entry,
            CONFLICT,
            "Duplicate setting",
            f"The renderer selector already sets {key} for a {managed[1]} game, and WinSteam appends its copy after this one when the game starts, so the value here is discarded. Remove it and use the renderer above.",
        )
    for rule in _RENDERER_SPECIAL_RULES:
        if rule.matches(key) and renderer not in rule.allowed:
            collector.add(entry, CONFLICT, rule.title, rule.reason(key, target))
    # The D7VK ddraw build is a narrower fork than DXVK and carries its own
    # logging names. SHARED_DXGI members are left out because the DXGI rule
    # above already says the same thing about them.
    if renderer == "d7vk" and key in D7VK_UNSUPPORTED and key not in SHARED_DXGI:
        collector.add(
            entry,
            CONFLICT,
            "Renderer mismatch",
            f"The D7VK build used for DirectX 3 through 7 has no reader for {key}. Use D7VK_LOG_LEVEL and D7VK_LOG_PATH for its logging, and set frame caps through DXVK_CONFIG.",
        )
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


def _join_renderers(names) -> str:
    labels = [_renderer_name(name) for name in sorted(names)]
    if len(labels) == 1:
        return labels[0]
    return ", ".join(labels[:-1]) + " and " + labels[-1]


def _validate_offered_renderer(
    entry: EnvEntry,
    renderer: Renderer,
    collector: _IssueCollector,
) -> None:
    """Warn using the very set that decides whether the switch is offered.

    The curated options already carry the renderers each variable reaches, and
    the editor greys a switch out and promises a launch warning when the
    selected renderer is not among them. Deriving the warning from that same
    set is what makes the promise true. Read off a second hand-written list, it
    drifts, and a greyed-out switch such as ENABLE_VKBASALT or ENABLE_HDR_WSI
    then reports nothing at all.
    """
    option = OPTION_BY_KEY.get(entry.key)
    if option is None or option.renderers >= ALL_RENDERERS:
        return
    if renderer in option.renderers:
        return
    # Turning a switch off on a renderer that never read it changes nothing
    # and asks for nothing, so it is not worth a warning. A switch whose whole
    # purpose is the off state, such as disabling a cache that is on by
    # default, is a real request and still is.
    if _is_enabled(option.value) and not _is_enabled(entry.value):
        return
    excluded = ALL_RENDERERS - option.renderers
    # Name whichever side is shorter. Spelling out seven allowed renderers to
    # say one is missing buries the answer in the list.
    if len(option.renderers) <= len(excluded):
        scope = "is only read by " + _join_renderers(option.renderers)
    else:
        scope = "is read by every renderer except " + _join_renderers(excluded)
    collector.add(
        entry,
        CONFLICT,
        "Renderer mismatch",
        f"{entry.key} {scope}. This game is set to "
        f"{_renderer_name(renderer)}, so it will have no effect.",
    )


def _validate_renderer_rule(
    entry: EnvEntry,
    renderer: Renderer,
    collector: _IssueCollector,
) -> None:
    if not renderer:
        return
    before = len(collector.issues)
    _validate_renderer_family(entry, renderer, collector)
    _validate_renderer_special(entry, renderer, collector)
    if len(collector.issues) == before:
        # Only when nothing more specific was said. The family and build rules
        # name the reason; this one is the catch-all that guarantees no
        # restricted switch can be silent.
        _validate_offered_renderer(entry, renderer, collector)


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
        detail = (
            "requires the AMD RDNA4 path"
            if entry.key in RDNA4_ONLY
            else "is read by the AMD Mesa driver stack"
        )
        collector.add(entry, CONFLICT, "GPU requirement", f"{entry.key} {detail}, but the selected game GPU is {vendor.upper()}.")


def _validate_value_rule(entry: EnvEntry, collector: _IssueCollector) -> None:
    value = entry.value.strip()
    if any(character.isspace() for character in entry.value):
        collector.add(entry, CONFLICT, "Invalid value", "WinSteam stores launch variables as space-separated KEY=VALUE assignments. Remove spaces from this value, including spaces around commas or equals signs.")
    _validate_log_value(entry, value, collector)
    _validate_fsr_value(entry, value, collector)
    _validate_renderer_config_value(entry, collector)
    _validate_pacing_value(entry, collector)
    _validate_upgrade_value(entry, value, collector)
    _validate_audio_value(entry, value, collector)
    _validate_driver_value(entry, value, collector)


VERSION_PATTERN = re.compile(r"[0-9]+(?:\.[0-9]+)*")
# protonfixes/optiscaler_nightly.py: "nightly", or one nightly by its date.
NIGHTLY_PATTERN = re.compile(r"nightly(?:-[0-9]{8})?")
# proton:1967-1991. The level has to be one of the five presets or Proton
# writes no DXVK_HUD at all; whatever follows the first comma is passed on.
PROTON_HUD_PATTERN = re.compile(r"(?:0|[1-5](?:,.*)?)")
AUDIO_DRIVERS = frozenset({"pipewire", "pulse", "alsa"})
VIDEO_ORIENTATIONS = frozenset({
    "none", "clockwise", "rotate-180", "counterclockwise",
    "horizontal-flip", "vertical-flip", "upper-left-diagonal",
    "upper-right-diagonal", "automatic",
})
PRESENT_MODES = frozenset({"immediate", "mailbox", "fifo", "relaxed"})
VKD3D_PRESENT_MODES = frozenset({
    "IMMEDIATE", "MAILBOX", "FIFO", "FIFO_RELAXED", "FIFO_LATEST_READY",
})
OPTISCALER_DLLS = frozenset({"dxgi.dll", "d3d12.dll", "dbghelp.dll"})


def _validate_upgrade_value(
    entry: EnvEntry,
    value: str,
    collector: _IssueCollector,
) -> None:
    """The OptiScaler switch doubles as a request for one release.

    protonfixes reads it with get_version(), which treats anything other than
    0 or 1 as the version to download, so an accidental word here does not
    fail: it quietly fetches whatever the manifest lists last.
    """
    if entry.key not in VERSIONED_UPGRADES:
        return
    if value in {"0", "1", "default"} or VERSION_PATTERN.fullmatch(value):
        return
    if NIGHTLY_PATTERN.fullmatch(value):
        return
    if value.startswith("nightly-"):
        # The same test optiscaler_nightly.is_nightly() makes. Its resolve()
        # then raises on a tag that is not eight digits, so this one fails
        # outright instead of falling back.
        collector.add(
            entry,
            CONFLICT,
            "Invalid value",
            f"{entry.key} names a nightly as nightly, or as nightly-YYYYMMDD "
            "to pin one (eight digits). Proton refuses any other "
            "nightly tag, so this value does not install the build it asks "
            "for.",
        )
        return
    collector.add(
        entry,
        CONFLICT,
        "Invalid value",
        f"{entry.key} takes 0, 1, nightly, or the version to download, such "
        "as 0.9.4. Proton matches a version as a fragment and silently falls "
        "back to the newest build when nothing matches, so a value like this "
        "downloads something you did not ask for.",
    )


def _is_nonneg_rate(value: str) -> bool:
    try:
        rate = float(value)
    except ValueError:
        return False
    return math.isfinite(rate) and rate >= 0


def _int_in_range(low: int, high: int) -> "Callable[[str], bool]":
    def check(value: str) -> bool:
        try:
            return low <= int(value) <= high
        except ValueError:
            return False
    return check


def _is_bit(value: str) -> bool:
    return value.strip() in {"0", "1"}


@dataclass(frozen=True)
class _ValueRule:
    """A value check keyed on the entry name, reporting a fixed message."""

    applies: "Callable[[str], bool]"
    valid: "Callable[[str], bool]"
    message: "Callable[[EnvEntry], str]"


def _audio_driver_invalid(value: str) -> bool:
    named = [name for name in value.lower().split(",") if name]
    return not named or any(name not in AUDIO_DRIVERS for name in named)


def _optiscaler_config_errors(entry: EnvEntry, value: str, collector: _IssueCollector) -> None:
    for option in (part for part in value.split(";") if part):
        name, separator, setting = option.partition("=")
        if not separator or not setting or "." not in name:
            collector.add(entry, CONFLICT, "Invalid value", f"PROTON_OPTISCALER_CONFIG option {option!r} needs the form Section.Option=value, with several separated by semicolons.")


def _block_hosts_errors(entry: EnvEntry, value: str, collector: _IssueCollector) -> None:
    hosts = [host for host in re.split(r"[;,]", value) if host]
    if len(hosts) > 16:
        collector.add(entry, CONFLICT, "Invalid value", "WINE_BLOCK_HOSTS holds at most 16 hosts. Wine ignores the rest.")
    if any(len(host) > 256 for host in hosts):
        collector.add(entry, CONFLICT, "Invalid value", "Each host in WINE_BLOCK_HOSTS may be at most 256 characters.")


_VALUE_LIST_RULES = (
    _ValueRule(
        lambda key: key == "WINEALSA_CHANNELS",
        lambda value: value in {"2", "4", "6", "8"},
        lambda entry: "WINEALSA_CHANNELS needs the number of speakers: 2 to disable spatial audio, 4 for two front and two rear, 6 for 5.1, or 8 for 7.1.",
    ),
    _ValueRule(
        lambda key: key == "WINEALSA_SPATIAL",
        lambda value: value in {"0", "1"},
        lambda entry: "WINEALSA_SPATIAL needs 0 or 1.",
    ),
    _ValueRule(
        lambda key: key == "WINE_AUDIO_DRIVER",
        lambda value: not _audio_driver_invalid(value),
        lambda entry: f"WINE_AUDIO_DRIVER is a comma-separated list of the drivers this build ships: {', '.join(sorted(AUDIO_DRIVERS))}. The default order is pipewire,pulse,alsa.",
    ),
    _ValueRule(
        lambda key: key == "PROTON_GST_VIDEO_ORIENTATION",
        lambda value: value.lower() in VIDEO_ORIENTATIONS,
        lambda entry: f"PROTON_GST_VIDEO_ORIENTATION takes a gstreamer videoflip method: {', '.join(sorted(VIDEO_ORIENTATIONS))}.",
    ),
    _ValueRule(
        lambda key: key == "MESA_VK_WSI_PRESENT_MODE",
        lambda value: value.lower() in PRESENT_MODES,
        lambda entry: f"MESA_VK_WSI_PRESENT_MODE needs one of {', '.join(sorted(PRESENT_MODES))}.",
    ),
    _ValueRule(
        lambda key: key == "RADV_TEX_ANISO",
        lambda value: value in {"1", "2", "4", "8", "16"},
        lambda entry: "RADV_TEX_ANISO needs 1, 2, 4, 8, or 16.",
    ),
    _ValueRule(
        lambda key: key == "PROTON_OPTISCALER_NAME",
        lambda value: value.lower() in OPTISCALER_DLLS,
        lambda entry: f"OptiScaler can only be injected under one of {', '.join(sorted(OPTISCALER_DLLS))}. It defaults to dxgi.dll.",
    ),
)


def _is_cursor_scale(value: str) -> bool:
    # winewayland.drv get_cursor_size(): strtod over the whole string, finite,
    # and from 0.25 through 8. Anything else is logged and read as 1.
    try:
        scale = float(value)
    except ValueError:
        return False
    return math.isfinite(scale) and 0.25 <= scale <= 8.0


# Value grammars of the switches the salkim builds added. The first three are
# compared against the exact string "1" by their readers, so a "true" or a
# version number reads as off without a word.
_SALKIM_VALUE_RULES = (
    _ValueRule(
        lambda key: key == "PROTON_UPSCALER_UPGRADE",
        _is_bit,
        lambda entry: "PROTON_UPSCALER_UPGRADE is only switched on by the exact value 1. A version number no longer selects anything, because each build pins the library versions it downloads, so this value leaves the upgrade off.",
    ),
    _ValueRule(
        lambda key: key == "PROTON_RADV",
        _is_bit,
        lambda entry: "PROTON_RADV is only switched on by the exact value 1. Any other value leaves the system driver in place.",
    ),
    _ValueRule(
        lambda key: key == "WINE_HIDE_AMD_CPU",
        _is_bit,
        lambda entry: "WINE_HIDE_AMD_CPU is only switched on by the exact value 1.",
    ),
    _ValueRule(
        lambda key: key == "PROTON_HUD",
        lambda value: bool(PROTON_HUD_PATTERN.fullmatch(value)),
        lambda entry: "PROTON_HUD needs a level from 1 through 5, optionally followed by a comma and more DXVK_HUD items, such as 3,scale=1.25. With any other level Proton shows no HUD at all.",
    ),
    _ValueRule(
        lambda key: key == "PROTON_WAYLAND_CURSOR_SCALE",
        _is_cursor_scale,
        lambda entry: "PROTON_WAYLAND_CURSOR_SCALE needs a number from 0.25 through 8, such as 1.5. The Wayland driver ignores anything else and draws the cursor at its normal size.",
    ),
)


def _validate_audio_value(
    entry: EnvEntry,
    value: str,
    collector: _IssueCollector,
) -> None:
    for rule in _VALUE_LIST_RULES:
        if rule.applies(entry.key) and not rule.valid(value):
            collector.add(entry, CONFLICT, "Invalid value", rule.message(entry))
    if entry.key == "WINE_BLOCK_HOSTS":
        _block_hosts_errors(entry, value, collector)


def _validate_driver_value(
    entry: EnvEntry,
    value: str,
    collector: _IssueCollector,
) -> None:
    if entry.key == "PROTON_OPTISCALER_CONFIG":
        _optiscaler_config_errors(entry, value, collector)
    for rule in _SALKIM_VALUE_RULES:
        if rule.applies(entry.key) and not rule.valid(value):
            collector.add(entry, CONFLICT, "Invalid value", rule.message(entry))


def _validate_renderer_config_value(
    entry: EnvEntry,
    collector: _IssueCollector,
) -> None:
    if entry.key == "DXVK_CONFIG":
        _validate_dxvk_config(entry, collector)
    if entry.key == "WINE_D3D_CONFIG":
        _validate_wined3d_config(entry, collector)


_PACING_VALUE_RULES = (
    _ValueRule(
        lambda key: key == "DXVK_FRAME_PACE",
        lambda value: bool(re.fullmatch(
            r"(?:low-latency|max-frame-latency|min-latency|low-latency-vrr-[1-9][0-9]*)",
            value.strip(),
        )),
        lambda entry: "DXVK does not recognize this pacing mode. Use low-latency, max-frame-latency, min-latency, or low-latency-vrr followed by the refresh rate.",
    ),
    _ValueRule(
        lambda key: key in {"DXVK_FRAME_RATE", "VKD3D_FRAME_RATE", "PROTON_FRAME_RATE"},
        _is_nonneg_rate,
        lambda entry: f"{entry.key} needs a non-negative frame rate. A value of 0 disables its limiter.",
    ),
    _ValueRule(
        lambda key: key == "VKD3D_SWAPCHAIN_LATENCY_FRAMES",
        _int_in_range(1, 16),
        lambda entry: "VKD3D_SWAPCHAIN_LATENCY_FRAMES must be a whole number from 1 through 16.",
    ),
    _ValueRule(
        lambda key: key == "VKD3D_SWAPCHAIN_PRESENT_MODE",
        lambda value: value.strip().upper() in VKD3D_PRESENT_MODES,
        lambda entry: f"VKD3D_SWAPCHAIN_PRESENT_MODE needs one of {', '.join(sorted(VKD3D_PRESENT_MODES))}.",
    ),
    _ValueRule(
        lambda key: key == "VKD3D_SWAPCHAIN_IMAGES",
        _int_in_range(2, 8),
        lambda entry: "VKD3D_SWAPCHAIN_IMAGES must be a whole number from 2 through 8.",
    ),
    _ValueRule(
        lambda key: key in SMOOTH_MOTION_KEYS,
        _is_bit,
        lambda entry: f"{entry.key} needs 0 or 1.",
    ),
    _ValueRule(
        lambda key: key in SAREK_ONLY,
        _is_bit,
        lambda entry: f"{entry.key} needs 0 or 1.",
    ),
)


def _validate_pacing_value(
    entry: EnvEntry,
    collector: _IssueCollector,
) -> None:
    for rule in _PACING_VALUE_RULES:
        if rule.applies(entry.key) and not rule.valid(entry.value):
            collector.add(entry, CONFLICT, "Invalid value", rule.message(entry))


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


def _validate_smooth_motion(active, collector, game_bitness):
    smooth = active.get("NVPRESENT_ENABLE_SMOOTH_MOTION")
    queue_family = active.get("NVPRESENT_QUEUE_FAMILY")
    if smooth:
        collector.add(
            smooth,
            CONFLICT,
            "Smooth Motion guidance",
            "Smooth Motion is intended for games without native DLSS Frame Generation. Do not use both at once because that can reduce performance and create visual artifacts. If the game provides DLSS Frame Generation, enable it in the game's settings instead. A non-DirectX 12 title may also need PROTON_UPSCALER_UPGRADE=1. Smooth Motion requires a 64-bit DirectX 11, DirectX 12, or Vulkan game. DXVK and VKD3D are supported.",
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
        _report_all(smooth, [dlss_fg], "Frame generation conflict", reason, collector)


def _validate_nvapi_blockers(active, collector):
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


def _validate_nvapi_conflicts(
    active: dict[str, EnvEntry],
    collector: _IssueCollector,
    game_bitness: int | None,
) -> None:
    _validate_smooth_motion(active, collector, game_bitness)
    _validate_nvapi_blockers(active, collector)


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


def _validate_sarek_missing(active, collector):
    for key in SAREK_ONLY:
        entry = active.get(key)
        if entry:
            collector.add(
                entry,
                CONFLICT,
                "Missing Sarek",
                f"{key} is implemented only by DXVK Sarek. Add PROTON_DXVK_SAREK=1 or remove this option.",
            )


def _validate_sarek_active(sarek, active, effective, collector):
    nvapi_entries = [
        entry for key, entry in active.items() if _is_sarek_nvapi_option(key)
    ]
    if nvapi_entries:
        reason = "The installed Proton build disables DXVK-NVAPI when PROTON_DXVK_SAREK is active. NVAPI, DLSS, and Reflex options cannot work on this path. Remove the NVAPI feature or turn off Sarek."
        _report_all(sarek, nvapi_entries, "Sarek NVAPI conflict", reason, collector)

    anticheat = [
        active[key] for key in ("PROTON_EAC_RUNTIME", "PROTON_BATTLEYE_RUNTIME")
        if key in active
    ]
    if anticheat:
        reason = "PROTON_DXVK_SAREK is built from the DXVK async branch, which should not be used with anti-cheat or multiplayer games. This environment also asks for an anti-cheat runtime. Turn Sarek off for this game."
        _report_all(sarek, anticheat, "Sarek anti-cheat warning", reason, collector)

    # Every assignment, not only the enabled ones: a build with no reader for
    # the name ignores "0" as thoroughly as it ignores "1".
    unsupported = sorted(
        (entry for key, entry in effective.items() if key in SAREK_UNSUPPORTED),
        key=lambda entry: entry.key,
    )
    if unsupported:
        names = ", ".join(entry.key for entry in unsupported)
        reason = f"The Sarek DXVK build has no reader for {names}. Sarek forked from an older DXVK and keeps its own names, such as DXVK_STATE_CACHE in place of DXVK_SHADER_CACHE, and it has no HDR path at all. Turn Sarek off or remove the setting."
        _report_all(sarek, unsupported, "Sarek build limitation", reason, collector)

    frame_pace = active.get("DXVK_FRAME_PACE")
    if frame_pace and frame_pace.value.startswith("low-latency-vrr-"):
        reason = "DXVK Sarek does not implement the VRR-aware frame pacing mode. Use low-latency, min-latency, or max-frame-latency with Sarek."
        _report_all(sarek, [frame_pace], "Sarek pacing limitation", reason, collector)

    config = active.get("DXVK_CONFIG")
    limitations = _sarek_d7vk_limitations(config.value) if config else []
    if config and limitations:
        feature_list = " and ".join(limitations)
        reason = f"The Sarek D7VK build does not support {feature_list}. Use ddraw.emulateFSAA=Forced for forced antialiasing, or use standard D7VK on a Vulkan 1.4 capable GPU."
        _report_all(sarek, [config], "Sarek D7VK limitation", reason, collector)


def _validate_sarek_conflicts(
    active: dict[str, EnvEntry],
    effective: dict[str, EnvEntry],
    collector: _IssueCollector,
) -> None:
    sarek = active.get("PROTON_DXVK_SAREK")
    if not sarek:
        _validate_sarek_missing(active, collector)
        return
    _validate_sarek_active(sarek, active, effective, collector)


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


# The Steam Input machinery, all of it read by winebus. Proton deletes these
# whenever it turns Steam Input off, so they are the things that quietly stop
# meaning anything.
STEAM_INPUT_NAMES = frozenset({
    "PROTON_EMULATE_STEAMINPUT", "PROTON_SPOOF_STEAMINPUT_VIDPID",
    "SDL_GAMECONTROLLER_ALLOW_STEAM_VIRTUAL_GAMEPAD",
    "SteamVirtualGamepadInfo",
})
SDL_INPUT_NAMES = frozenset({"PROTON_PREFER_SDL", "PROTON_USE_SDL"})


def _validate_sdl_input_override(
    sdl: EnvEntry,
    active: dict[str, EnvEntry],
    effective: dict[str, EnvEntry],
    collector: _IssueCollector,
) -> None:
    """Report the settings Proton assigns over once SDL input is selected."""
    # PROTON_ENABLE_HIDRAW is deliberately not reported against this path.
    # Proton does set PROTON_DISABLE_HIDRAW=1 here, but running a real
    # controller through the prefix with +hid tracing showed every one of its
    # interfaces still created as is_hidraw 1, with and without the SDL path.
    # There is no measured breakage to warn about, so there is no warning.
    raw = effective.get("PROTON_DISABLE_HIDRAW")
    if raw and not _is_enabled(raw.value):
        reason = (
            f"PROTON_DISABLE_HIDRAW={raw.value} asks to keep raw HID on, "
            f"but {sdl.key} makes Proton assign PROTON_DISABLE_HIDRAW=1 "
            "over it rather than defaulting it, so the value set here is "
            "discarded. Keep one of the two."
        )
        collector.add(sdl, CONFLICT, "Controller passthrough conflict", reason)
        collector.add(raw, CONFLICT, "Controller passthrough conflict", reason)

    steam_input = effective.get("PROTON_NO_STEAMINPUT")
    if steam_input and not _is_enabled(steam_input.value):
        reason = (
            f"PROTON_NO_STEAMINPUT={steam_input.value} asks for Steam Input, "
            f"but {sdl.key} makes Proton set PROTON_NO_STEAMINPUT=1 itself. "
            "SDL input and Steam Input are two paths for the same "
            "controller and only one of them runs."
        )
        collector.add(sdl, CONFLICT, "Steam Input conflict", reason)
        collector.add(steam_input, CONFLICT, "Steam Input conflict", reason)

    emulate = active.get("PROTON_EMULATE_STEAMINPUT")
    virtual = sorted(
        key for key in (
            "SDL_GAMECONTROLLER_ALLOW_STEAM_VIRTUAL_GAMEPAD",
            "SteamVirtualGamepadInfo",
        ) if key in effective
    )
    if virtual and not emulate:
        reason = (
            f"{sdl.key} makes Proton delete {_join_names(virtual)} unless "
            "PROTON_EMULATE_STEAMINPUT is also on, so the Steam virtual "
            "gamepad disappears and a game that only accepts it sees no "
            "controller. Add PROTON_EMULATE_STEAMINPUT=1 to keep it."
        )
        for key in virtual:
            collector.add(
                effective[key], CONFLICT,
                "Steam virtual gamepad conflict", reason,
            )
        collector.add(sdl, CONFLICT, "Steam virtual gamepad conflict", reason)

    ignore = effective.get("SDL_GAMECONTROLLER_IGNORE_DEVICES")
    if ignore:
        reason = (
            f"{sdl.key} makes Proton delete SDL_GAMECONTROLLER_IGNORE_DEVICES, "
            "so this list is dropped and the controllers it names come back."
        )
        collector.add(sdl, CONFLICT, "Controller filter conflict", reason)
        collector.add(ignore, CONFLICT, "Controller filter conflict", reason)


def _validate_controller_conflicts(
    active: dict[str, EnvEntry],
    effective: dict[str, EnvEntry],
    collector: _IssueCollector,
) -> None:
    """Which controller path actually runs, and what it silently switches off.

    Selecting SDL input assigns over the other controller settings, so nothing
    set here survives it:

        if "sdlinput" in self.compat_config:
            self.env["PROTON_DISABLE_HIDRAW"] = "1"
            self.env["PROTON_NO_STEAMINPUT"] = "1"
            del SDL_GAMECONTROLLER_IGNORE_DEVICES
            if not PROTON_EMULATE_STEAMINPUT:
                del SteamVirtualGamepadInfo
                del SDL_GAMECONTROLLER_ALLOW_STEAM_VIRTUAL_GAMEPAD

    The native Wayland driver is not a second such path. salkim has defaulted
    PROTON_NO_STEAMINPUT to 0 under it since
    cachyos-wineland-11.0-20260713.3 (proton:2344), so Steam Input is on under
    both Display backends unless it is switched off here.
    """
    sdl = next(
        (active[key] for key in sorted(SDL_INPUT_NAMES) if key in active), None
    )
    if sdl:
        _validate_sdl_input_override(sdl, active, effective, collector)

    no_steam_input = effective.get("PROTON_NO_STEAMINPUT")
    disabled_here = (no_steam_input is not None
                     and _is_enabled(no_steam_input.value))
    dependants = sorted(
        key for key in effective
        if key in STEAM_INPUT_NAMES and key != "PROTON_EMULATE_STEAMINPUT"
        and _is_enabled(effective[key].value)
    )
    if no_steam_input is not None and disabled_here and dependants:
        reason = (
            f"PROTON_NO_STEAMINPUT turns Steam Input off, and "
            f"{_join_names(dependants)} only {'configure' if len(dependants) > 1 else 'configures'} "
            "it. Remove one side."
        )
        for key in dependants:
            collector.add(
                effective[key], CONFLICT, "Steam Input conflict", reason
            )
        collector.add(
            no_steam_input, CONFLICT, "Steam Input conflict", reason
        )


# Variables whose only job is to switch on an implicit Vulkan layer. Each is
# useless on its own: if nothing on the machine declares the layer, setting the
# variable changes nothing at all and the setting looks applied.
# Where a Vulkan loader looks for implicit layers. The Flatpak entries matter
# because the games run inside the Flatpak Steam: a layer installed only on the
# host is not on the loader's path there, so "the package is installed" and
# "the game can use it" are different questions.
# System locations that ARE implicit-layer directories: the manifests sit
# directly inside, so they are read without any recursion.
LAYER_DIRS = (
    Path("/usr/share/vulkan/implicit_layer.d"),
    Path("/usr/local/share/vulkan/implicit_layer.d"),
    Path("/etc/vulkan/implicit_layer.d"),
    Path.home() / ".local/share/vulkan/implicit_layer.d",
)

# Flatpak runtime trees. The games run inside the Steam Flatpak, so a layer on
# the loader's path there matters even when it is not installed on the host.
# The manifests live at a fixed shape under each runtime's active deploy, so
# that shape is globbed directly: a plain rglob over /var/lib/flatpak/runtime
# scans the hundreds of thousands of unrelated files in every runtime and
# stalled the game panel for seconds on the first selection.
FLATPAK_RUNTIME_ROOTS = (
    Path("/var/lib/flatpak/runtime"),
    Path.home() / ".local/share/flatpak/runtime",
)
_FLATPAK_LAYER_GLOBS = (
    "*/*/*/active/files/share/vulkan/implicit_layer.d",
    "*/*/*/active/files/vulkan/implicit_layer.d",
)


def _tool_layer_roots():
    """Layers the selected Proton build carries itself.

    These are not on the loader's path to begin with. Proton puts them there
    when their variable asks for it, one add_vk_implicit_layer call per layer,
    so a layer found here is available even though a plain layer listing inside
    the sandbox does not show it.
    """
    if env.tool_dir is None:
        return ()
    return (Path(env.tool_dir) / "files/share",)


def _implicit_layer_dirs():
    """Every Vulkan implicit-layer directory the loader would consult, reached
    without recursively walking whole Flatpak runtime trees to find them."""
    yield from LAYER_DIRS
    for root in FLATPAK_RUNTIME_ROOTS:
        for pattern in _FLATPAK_LAYER_GLOBS:
            try:
                yield from root.glob(pattern)
            except OSError:
                continue
    for root in _tool_layer_roots():
        # The Proton build's own share tree is small; its layers sit one level
        # down, in per-layer directories or a plain vulkan/ one.
        for pattern in ("*/implicit_layer.d", "vulkan/implicit_layer.d"):
            try:
                yield from root.glob(pattern)
            except OSError:
                continue


def installed_layers(enable_variables: Iterable[str]) -> set[str]:
    """The subset of `enable_variables` whose implicit Vulkan layer is present.

    Matched by what a layer manifest declares rather than by package or file
    name, because the same layer ships under several names. Every manifest is
    read once and checked against all the variables, so the whole set is
    answered in one pass rather than a fresh walk of the directories per
    variable.
    """
    remaining = set(enable_variables)
    found: set[str] = set()
    for directory in _implicit_layer_dirs():
        if not remaining:
            break
        try:
            manifests = list(directory.glob("*.json"))
        except OSError:
            continue
        for manifest in manifests:
            try:
                text = manifest.read_text(errors="replace")
            except OSError:
                continue
            for variable in [v for v in remaining if v in text]:
                found.add(variable)
                remaining.discard(variable)
    return found


def layer_installed(enable_variable: str) -> bool:
    """Whether the implicit Vulkan layer switched on by this variable is
    present."""
    return enable_variable in installed_layers((enable_variable,))


LAYER_SWITCHES = {
    "ENABLE_VKBASALT": "vkBasalt",
    "ENABLE_VKSUMI": "vkSumi",
    "ENABLE_HDR_WSI": "the HDR WSI layer",
    "PYROVEIL": "Pyroveil",
    "ENABLE_GAMESCOPE_WSI": "the gamescope WSI layer",
}


def _validate_missing_layers(
    active: dict[str, EnvEntry],
    collector: _IssueCollector,
    installed_layers: Container[str] | None,
) -> None:
    """A layer switched on where no layer is installed.

    The caller decides what is installed, because that is a filesystem
    question and this module answers configuration questions. None means it
    could not be determined, which stays silent rather than guessing.
    """
    if installed_layers is None:
        return
    for key, label in sorted(LAYER_SWITCHES.items()):
        entry = active.get(key)
        if not entry or key in installed_layers:
            continue
        collector.add(
            entry, CONFLICT, "Layer not installed",
            f"{key} switches on {label}, and no layer that reads it was found "
            "in the Vulkan loader's search path or in the selected Proton "
            "build. The variable reaches the game and nothing acts on it, so "
            "this setting has no effect until the layer is installed.",
        )


def _validate_prerequisites(
    active: dict[str, EnvEntry],
    collector: _IssueCollector,
) -> None:
    prerequisites = (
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

    # upscalers/fsr.py: the frame generation switch is only passed on to Wine
    # once an FSR provider is active, and a provider comes from the upgrade
    # switch, from OptiScaler, or from a path given by hand.
    mlfg = active.get("PROTON_MLFG_UPGRADE")
    if mlfg and not {
        "PROTON_UPSCALER_UPGRADE", "PROTON_USE_OPTISCALER",
        "WINE_FSR4_PROVIDER",
    }.intersection(active):
        collector.add(mlfg, CONFLICT, "Missing prerequisite", "PROTON_MLFG_UPGRADE only takes effect once Proton has an FSR provider to hand to Wine. Add PROTON_UPSCALER_UPGRADE=1, or name one with WINE_FSR4_PROVIDER, or remove this option.")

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
    if mango is None or not mango_has_cap or renderer_cap is None:
        return
    reason = f"MangoHud and {renderer_cap.key} both limit frame rate. Two limiters can fight each other and worsen frame pacing. Set MangoHud fps_limit=0 or remove the renderer limiter."
    collector.add(mango, CONFLICT, "Frame limiter conflict", reason)
    collector.add(renderer_cap, CONFLICT, "Frame limiter conflict", reason)


def _validate_sync_conflicts(
    effective: dict[str, EnvEntry],
    collector: _IssueCollector,
) -> None:
    """The PROTON_NO_* switches and their wine aliases are one setting each.

    Written with opposite intent they do not both apply: Proton sets its own
    value last, so the wine variable is discarded without a word. The intent
    is read from the effective value of each, on or off: PROTON_NO_ESYNC on
    with WINEESYNC on is opposite, and so is PROTON_NO_ESYNC off with
    WINEESYNC off.
    """
    pairs = (
        ("PROTON_NO_ESYNC", "WINEESYNC", "esync"),
        ("PROTON_NO_FSYNC", "WINEFSYNC", "fsync"),
        ("PROTON_NO_NTSYNC", "WINENTSYNC", "ntsync"),
    )
    for disable_key, enable_key, name in pairs:
        disable = effective.get(disable_key)
        enable = effective.get(enable_key)
        if not disable or not enable:
            continue
        if not disable.value.strip() or not enable.value.strip():
            continue        # a blank value states no intent
        # One on and the other off is the same intent: the primitive off, or
        # the primitive on. Only the same switch position on both disagrees.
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


def _report_all(primary, secondaries, title, reason, collector):
    """Attach one reason to a primary entry and each of its counterparts."""
    collector.add(primary, CONFLICT, title, reason)
    for entry in secondaries:
        collector.add(entry, CONFLICT, title, reason)


def _validate_wow64_nvidia_libs(active, collector):
    wow64 = active.get("PROTON_USE_WOW64")
    nvidia_libs = sorted(
        (
            entry for key, entry in active.items()
            if key in {
                "PROTON_NVIDIA_LIBS", "PROTON_NVIDIA_LIBS_NO_32BIT",
                "PROTON_NVIDIA_NVCUDA", "PROTON_NVIDIA_NVENC",
                "PROTON_NVIDIA_NVML", "PROTON_NVIDIA_NVOPTIX",
            }
        ),
        key=lambda entry: entry.key,
    )
    if wow64 and nvidia_libs:
        names = ", ".join(entry.key for entry in nvidia_libs)
        reason = f"The alternative NVIDIA libraries are incompatible with the WoW64 path. Proton disables {names} without a word when PROTON_USE_WOW64 is set. Keep one of the two."
        _report_all(wow64, nvidia_libs, "NVIDIA library conflict", reason, collector)


def _validate_upscaler_info_watermarks(active, collector):
    indicator = active.get("PROTON_UPSCALER_INFO")
    watermarks = [
        active[key] for key in ("FSR_WATERMARK", "FSR_FG_WATERMARK")
        if key in active
    ]
    if indicator and watermarks:
        names = " and ".join(entry.key for entry in watermarks)
        reason = f"PROTON_UPSCALER_INFO already sets FSR_WATERMARK=1 and FSR_FG_WATERMARK=1. Setting {names} as well says the same thing twice. Keep the indicator switch alone."
        _report_all(indicator, watermarks, "Duplicate watermark setting", reason, collector)


def _validate_proton_hud(active, effective, collector):
    """PROTON_HUD is a shorthand for DXVK_HUD, and loses to the real thing.

        if "DXVK_HUD" not in self.env and hud_level in hud_presets:
            self.env["DXVK_HUD"] = hud_presets[hud_level]         # proton:1988

    A DXVK_HUD that is set at all, even to 0, keeps the preset from being
    written.
    """
    preset = active.get("PROTON_HUD")
    hud = effective.get("DXVK_HUD")
    if preset and hud:
        reason = f"PROTON_HUD only fills in DXVK_HUD when that variable is not set, and DXVK_HUD={hud.value} is set here, so the preset level is ignored. Keep one of the two."
        _report_all(preset, [hud], "HUD preset override", reason, collector)


def _validate_bundled_radv(active, effective, collector):
    """mesa.py:139: the bundled driver is not selected over an explicit one."""
    radv = active.get("PROTON_RADV")
    added = effective.get("VK_ADD_DRIVER_FILES")
    if radv and added:
        reason = "Proton does not switch to its bundled RADV while VK_ADD_DRIVER_FILES is set: it keeps the drivers that variable names and logs that it could not enable the bundled one, so PROTON_RADV does nothing here. Remove one of the two."
        _report_all(radv, [added], "Bundled RADV conflict", reason, collector)


def _validate_proton_log_winedebug(active, effective, collector):
    log = active.get("PROTON_LOG")
    debug = effective.get("WINEDEBUG")
    if log and debug and debug.value.strip() == "-all":
        reason = "PROTON_LOG asks Proton for a debug log, but WINEDEBUG=-all turns off every Wine channel and is set explicitly here, so it wins over the channels PROTON_LOG would have selected. The log will contain no Wine output. Remove WINEDEBUG."
        _report_all(log, [debug], "Logging conflict", reason, collector)


def _validate_local_shader_cache(active, effective, collector):
    shader_cache = active.get("PROTON_LOCAL_SHADER_CACHE")
    overridden = sorted(
        (entry for key, entry in effective.items() if key in SHADER_CACHE_NAMES),
        key=lambda entry: entry.key,
    )
    if shader_cache and overridden:
        names = ", ".join(entry.key for entry in overridden)
        reason = f"PROTON_LOCAL_SHADER_CACHE writes {names} itself, pointing at this game's Steam shader cache directory. It only fills in names that are not already set, so the value here wins and the local cache is split between two places."
        _report_all(shader_cache, overridden, "Shader cache override", reason, collector)


def _validate_feature_conflicts(
    active: dict[str, EnvEntry],
    effective: dict[str, EnvEntry],
    collector: _IssueCollector,
) -> None:
    """Relations the upstream documentation states but the names do not show.

    Each of these is a pair that reads as fine on its own and quietly does
    nothing, or does something else, once the other half is present.
    """
    _validate_wow64_nvidia_libs(active, collector)
    _validate_upscaler_info_watermarks(active, collector)
    _validate_proton_hud(active, effective, collector)
    _validate_bundled_radv(active, effective, collector)
    _validate_audio_driver_conflicts(effective, collector)
    _validate_default_values(effective, collector)
    _validate_proton_log_winedebug(active, effective, collector)
    _validate_local_shader_cache(active, effective, collector)


def _validate_default_values(
    effective: dict[str, EnvEntry],
    collector: _IssueCollector,
) -> None:
    """Assignments that restate what the installed stack already does.

    Worth saying out loud rather than leaving alone: a switch that repeats the
    default reads as "this is on because I turned it on", which is exactly the
    misreading that leads someone to set the wrong half of a pair.
    """
    for key, entry in effective.items():
        default = DEFAULT_VALUES.get(key)
        if default is None or default.lower() != entry.value.strip().lower():
            continue
        if key in APP_MANAGED_NAMES:
            # Already reported against the control that owns the setting, and
            # that message asks for the same edit.
            continue
        if key == "WINEDEBUG" and "PROTON_LOG" in effective:
            # Not inert in this combination: Proton picks its logging channels
            # with setdefault, so an explicit -all beats them. The logging
            # conflict rule says that, and says it more usefully.
            continue
        collector.add(
            entry,
            CONFLICT,
            "Already the default",
            f"{key} is already {default} in the installed stack, so this assignment changes nothing. Remove it, or set the opposite value if that is what you meant.",
        )


def _validate_audio_driver_conflicts(
    effective: dict[str, EnvEntry],
    collector: _IssueCollector,
) -> None:
    driver = effective.get("WINE_AUDIO_DRIVER")
    named = (
        [name for name in driver.value.lower().split(",") if name]
        if driver else ["pipewire", "pulse", "alsa"]
    )
    pipewire = effective.get("PROTON_USE_PIPEWIRE")
    if driver and pipewire:
        wanted = _is_enabled(pipewire.value)
        listed = "pipewire" in named
        if wanted != listed:
            reason = (
                "PROTON_USE_PIPEWIRE asks for the PipeWire driver while "
                if wanted else
                "PROTON_USE_PIPEWIRE turns the PipeWire driver off while "
            ) + f"WINE_AUDIO_DRIVER is {driver.value!r}. Wine follows the driver list, so these two disagree about which driver the game gets."
            collector.add(pipewire, CONFLICT, "Audio driver conflict", reason)
            collector.add(driver, CONFLICT, "Audio driver conflict", reason)
    # mmdevapi walks the list and keeps the first driver that starts. pipewire
    # and pulse both start on a normal desktop, so alsa is only reached when it
    # is named first.
    alsa_first = named[0] == "alsa" if named else False
    for key in ("WINEALSA_CHANNELS", "WINEALSA_SPATIAL"):
        entry = effective.get(key)
        if not entry or alsa_first:
            continue
        current = (
            f"WINE_AUDIO_DRIVER is {driver.value!r}" if driver
            else "the driver list defaults to pipewire,pulse,alsa"
        )
        collector.add(
            entry,
            CONFLICT,
            "Audio driver conflict",
            f"{key} is only read by winealsa.drv, but {current}, so Wine starts a different driver and never reaches ALSA. Set WINE_AUDIO_DRIVER=alsa or remove this setting.",
        )


def _validate_active_conflicts(
    active: dict[str, EnvEntry],
    effective: dict[str, EnvEntry],
    collector: _IssueCollector,
    game_bitness: int | None,
) -> None:
    groups = (
        (("DXVK_HDR", "DXVK_NO_HDR"), "HDR conflict", "DXVK_HDR enables HDR while DXVK_NO_HDR disables it. Keep only the setting that matches the result you want."),
        (("PROTON_DISABLE_NVAPI", "PROTON_FORCE_NVAPI"), "NVAPI conflict", "PROTON_DISABLE_NVAPI disables NVAPI while PROTON_FORCE_NVAPI forces it on. These settings request opposite behavior."),
        (("PROTON_USE_WINED3D", "PROTON_DXVK_LOWLATENCY"), "Renderer conflict", "PROTON_USE_WINED3D replaces DXVK with WineD3D, while PROTON_DXVK_LOWLATENCY selects a DXVK build. Only one renderer can handle the game."),
        (("PROTON_USE_WINED3D", "PROTON_DXVK_SAREK"), "Renderer conflict", "PROTON_USE_WINED3D replaces DXVK with WineD3D, while PROTON_DXVK_SAREK selects the Sarek DXVK build. Only one renderer can handle the game."),
        (("PROTON_DXVK_SAREK", "PROTON_DXVK_LOWLATENCY"), "DXVK build conflict", "PROTON_DXVK_SAREK and PROTON_DXVK_LOWLATENCY select different DXVK builds for the same DLLs. Choose the build this game needs."),
        (("DXVK_FRAME_RATE", "VKD3D_FRAME_RATE", "PROTON_FRAME_RATE"), "Frame limiter conflict", "These variables are different frame-cap inputs. The installed protonfixes code gives DXVK_FRAME_RATE first priority, then VKD3D_FRAME_RATE, then PROTON_FRAME_RATE. Keep only the cap for the selected renderer."),
        (("WINE_ENABLE_HARDWARE_SCHEDULING", "WINE_DISABLE_HARDWARE_SCHEDULING"), "Hardware scheduling conflict", "One variable enables hardware scheduling while the other disables it. Keep only the behavior this game needs."),
        (("PROTON_ENABLE_HIDRAW", "PROTON_DISABLE_HIDRAW"), "Controller input conflict", "One variable enables raw HID while the other disables it. Keep only the behavior this game needs."),
    )
    for keys, category, reason in groups:
        collector.conflict_group(active, keys, category, reason)
    _validate_sync_conflicts(effective, collector)
    _validate_nvapi_conflicts(active, collector, game_bitness)
    _validate_sarek_conflicts(active, effective, collector)
    _validate_prerequisites(active, collector)
    _validate_frame_limiter_conflict(active, collector)
    _validate_fullscreen_hack_conflicts(active, collector)
    _validate_feature_conflicts(active, effective, collector)
    _validate_controller_conflicts(active, effective, collector)

    low_latency = active.get("PROTON_DXVK_LOWLATENCY")
    config_entry = active.get("DXVK_CONFIG")
    config_enables_async = config_entry and re.search(
        r"(?:^|[;,])\s*dxvk\.enableAsync\s*=\s*(?:true|1)(?:[;,]|$)",
        config_entry.value,
        re.IGNORECASE,
    )
    # DXVK_ASYNC is not checked here: no installed DXVK build reads it, so it
    # is reported once, as a retired name, and not twice.
    if low_latency and config_entry is not None and config_enables_async:
        reason = "PROTON_DXVK_LOWLATENCY forces DXVK async compilation off. Remove the dxvk.enableAsync=True setting so the environment does not request both behaviors."
        collector.add(low_latency, CONFLICT, "DXVK compilation conflict", reason)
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

    PROTON_FORCE_NVAPI is deliberately not checked. It is the switch whose
    whole purpose is answering for a non-NVIDIA GPU, and Proton implements it
    by setting exactly the escape hatch this rule looks for:

        if "forcenvapi" in self.compat_config:
            self.env["DXVK_NVAPI_ALLOW_OTHER_DRIVERS"] = "1"
            self.env["DXVK_NVAPI_DRIVER_VERSION"] = "99999"
            self.env["WINE_HIDE_AMD_GPU"] = "1"

    Warning about it told the user to add a variable the option already adds.
    """
    vendor = gpu_vendor.lower()
    if vendor in ("", "nvidia"):
        return
    if active.get("DXVK_NVAPI_ALLOW_OTHER_DRIVERS") or active.get("PROTON_FORCE_NVAPI"):
        return
    for key in ("DXVK_ENABLE_NVAPI",):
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


def _how_to_undo(names: Sequence[str],
                 sandbox: SandboxEnvironment) -> str:
    """Where to remove these, which is a file rather than a command.

    flatpak override has no inverse for an [Environment] entry: --unset-env
    adds the name to unset-environment, which erases the variable rather than
    releasing it. So the advice is the file, not a command line.
    """
    files = sorted({
        sandbox.origin_path.get(name, "") for name in names
    } - {""})
    if not files:
        return (
            "These come from the Steam Flatpak's own manifest, so they cannot "
            "be edited; override them per game only if the sandbox lets that "
            "value through."
        )
    where = files[0] if len(files) == 1 else " and ".join(files)
    return (
        f"Delete them from the [Environment] and unset-environment lines of "
        f"{where}, or use Flatseal."
    )


def _origin_phrase(names: Sequence[str],
                   sandbox: SandboxEnvironment) -> str:
    """Name the file when they all came from one, and generalise when not."""
    sources = {sandbox.origin.get(name, "") for name in names}
    sources.discard("")
    if len(sources) == 1:
        return sources.pop()
    return "your Flatpak overrides"


def _validate_sandbox(
    effective: dict[str, EnvEntry],
    sandbox: "SandboxEnvironment | None",
    collector: _IssueCollector,
    game_gpu: "GameGpu | None" = None,
) -> None:
    """What the Flatpak sandbox does to these variables on the way in.

    WinSteam exports them on the host and lets flatpak run carry them across,
    so anything the sandbox assigns or unsets replaces the value chosen here
    without appearing anywhere in this window.

    One reason per group, not per variable. The panel shows every reason a
    group carries, and a paragraph per variable pushed the later ones off the
    bottom of the box: seven findings, three of them readable.
    """
    if sandbox is None:
        return
    _report_sandbox_removed(effective, sandbox, collector)
    _report_sandbox_overridden(effective, sandbox, collector)
    _report_sandbox_managed_cleared(effective, sandbox, collector, game_gpu)
    _report_sandbox_managed_forced(effective, sandbox, collector, game_gpu)
    _report_sandbox_forced(effective, sandbox, collector)


def _report_sandbox_removed(effective, sandbox, collector):
    removed = sorted(key for key in effective if key in sandbox.cleared)
    if not removed:
        return
    reason = (
        f"The Steam Flatpak removes {_join_names(removed)} on the way in, "
        f"because of {_origin_phrase(removed, sandbox)}. The game starts "
        f"without {'them' if len(removed) > 1 else 'it'} however "
        f"{'they are' if len(removed) > 1 else 'it is'} set here. "
        + _how_to_undo(removed, sandbox)
    )
    for key in removed:
        collector.add(
            effective[key], CONFLICT,
            "Removed by the Flatpak sandbox", reason,
        )


def _report_sandbox_overridden(effective, sandbox, collector):
    overridden = sorted(
        key for key, entry in effective.items()
        if key in sandbox.assigned and sandbox.assigned[key] != entry.value
    )
    if not overridden:
        return
    forced_values = ", ".join(
        f"{key}={sandbox.assigned[key]}" for key in overridden
    )
    reason = (
        f"The Steam Flatpak sets {forced_values} on the way in, because of "
        f"{_origin_phrase(overridden, sandbox)}, replacing what is chosen "
        "here. The sandbox wins. "
        + _how_to_undo(overridden, sandbox)
    )
    for key in overridden:
        collector.add(
            effective[key], CONFLICT,
            "Overridden by the Flatpak sandbox", reason,
        )


# The variables WinSteam sets for itself rather than through this editor never
# appear in `effective`, so erasing one of them in the sandbox silently stops
# the chosen game GPU from reaching the game. Which ones those are depends on
# the GPU: told the game's (game_gpu), only a name WinSteam exports for it is
# a finding. Not told, every GPU name is.
def _report_sandbox_managed_cleared(effective, sandbox, collector,
                                    game_gpu=None):
    if game_gpu is not None and game_gpu.scripted:
        return
    managed_cleared = sorted(
        key for key in sandbox.cleared
        if key not in effective and key in MANAGED_GPU_NAMES
        and (game_gpu is None or key in game_gpu.exports)
    )
    if not managed_cleared:
        return
    reason = (
        f"The Steam Flatpak removes {_join_names(managed_cleared)} on the "
        f"way in, because of {_origin_phrase(managed_cleared, sandbox)}. "
        "WinSteam sets these from the GPU profile rather than from this "
        f"list, so {'they never reach' if len(managed_cleared) > 1 else 'it never reaches'} "
        "the game and the chosen game GPU is not applied. "
        + _how_to_undo(managed_cleared, sandbox)
    )
    for key in managed_cleared:
        collector.add(
            EnvEntry(key, "", "sandbox"), CONFLICT,
            "Removed by the Flatpak sandbox", reason,
        )


# A GPU variable the sandbox sets beats the profile only when it steers
# somewhere else. Told the game's GPU, a pin that leaves the game on it is not
# a finding: the overrides and the profile say the same thing.
def _report_sandbox_managed_forced(effective, sandbox, collector,
                                   game_gpu=None):
    if game_gpu is not None and game_gpu.scripted:
        return
    managed_forced = sorted(
        key for key in sandbox.assigned
        if key not in effective and key in MANAGED_GPU_NAMES
        and (game_gpu is None
             or not game_gpu.agrees(key, sandbox.assigned[key]))
    )
    if not managed_forced:
        return
    values = ", ".join(f"{key}={sandbox.assigned[key]}" for key in managed_forced)
    reason = (
        f"The Steam Flatpak sets {values} on the way in, because of "
        f"{_origin_phrase(managed_forced, sandbox)}. WinSteam sets these "
        "from the GPU profile, so the sandbox picks the game GPU instead "
        "and the profile above has no effect. "
        + _how_to_undo(managed_forced, sandbox)
    )
    for key in managed_forced:
        collector.add(
            EnvEntry(key, sandbox.assigned[key], "sandbox"), CONFLICT,
            "Overridden by the Flatpak sandbox", reason,
        )


def _report_sandbox_forced(effective, sandbox, collector):
    forced = sorted(
        key for key in sandbox.assigned
        if key not in effective
        and key not in MANAGED_GPU_NAMES
        and _is_known(key)
    )
    if not forced:
        return
    reason = (
        f"{'These are' if len(forced) > 1 else 'This is'} applied to every "
        f"game by {_origin_phrase(forced, sandbox)}, not by WinSteam, and "
        f"{'are' if len(forced) > 1 else 'is'} in effect even though "
        f"nothing here selects {'them' if len(forced) > 1 else 'it'}. "
        + _how_to_undo(forced, sandbox)
    )
    for key in forced:
        collector.add(
            EnvEntry(key, sandbox.assigned[key], "sandbox"),
            CONFLICT, "Forced by the Flatpak sandbox", reason,
        )


def _join_names(names: Sequence[str]) -> str:
    if len(names) == 1:
        return names[0]
    return ", ".join(names[:-1]) + " and " + names[-1]


def validate_environment(
    entries: Sequence[EnvEntry],
    renderer: Renderer,
    gpu_vendor: str = "",
    game_bitness: int | None = None,
    sandbox: "SandboxEnvironment | None" = None,
    installed_layers: Container[str] | None = None,
    game_gpu: "GameGpu | None" = None,
) -> list[EnvIssue]:
    """Return precise issues for a combined global and per-game environment.

    `game_gpu` is what the GPU profile does for the selected game GPU. With
    it the sandbox check reports only the GPU overrides that beat that
    choice; without it, every one.
    """
    if renderer not in VALID_RENDERERS:
        raise ValueError(f"unsupported renderer: {renderer!r}")
    collector = _IssueCollector()
    by_key: dict[str, list[EnvEntry]] = defaultdict(list)
    for entry in entries:
        by_key[entry.key].append(entry)
        _validate_entry(entry, renderer, gpu_vendor, collector)
    _validate_duplicates(by_key, collector)
    effective = {key: matching[-1] for key, matching in by_key.items()}
    active = {
        key: entry for key, entry in effective.items()
        if _is_enabled(entry.value)
    }
    _validate_nvapi_gpu(active, collector, gpu_vendor)
    _validate_active_conflicts(active, effective, collector, game_bitness)
    _validate_missing_layers(active, collector, installed_layers)
    _validate_sandbox(effective, sandbox, collector, game_gpu)
    return collector.issues
