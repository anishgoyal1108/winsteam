"""Read, validate, and activate per-game renderer compatibility files."""

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
from collections.abc import Mapping

from winsteam.env import config_path, env
from winsteam.severity import CONFLICT, UNKNOWN, Severity
from winsteam.atomicfile import atomic_write
from winsteam.renderer.dxwrapper import (
    FALSE_VALUES,
    TRUE_VALUES,
    parse_ini,
    parse_ini_issues,
    render_ini,
)
from winsteam.renderer.options import (
    OPTION_BY_KEY,
    RENDERER_OPTIONS,
    RendererOption,
    environment_enabled,
    option_supported_by_sarek,
    option_supported_by_environment,
)


@dataclass(frozen=True)
class ConfigIssue:
    severity: Severity
    category: str
    key: str
    reason: str


LINE_PATTERN = re.compile(r"^\s*([^#;][^=]*?)\s*=\s*(.*?)\s*$")
# Stands in for an option the catalog does not know, so a hand-edited key can
# be asked for its kind without a second branch at every call site.
_NO_OPTION = RendererOption("", "", "", frozenset())
def _atomic_write(path: Path, text: str) -> None:
    atomic_write(path, text.encode("utf-8"))


def config_root() -> Path:
    return config_path().parent / "renderers"


def active_config_root() -> Path:
    """Where the files a *running game* has to open are written.

    Deliberately not beside the saved settings. The launcher runs on the host,
    the game runs inside the Steam Flatpak, and the sandbox cannot read
    ~/.config: measured by opening a written file from inside the sandbox, a
    DXVK_CONFIG_FILE or VKBASALT_CONFIG_FILE pointing there is a path the game
    fails to open, and both renderers fall back to their own defaults without
    saying anything. winsteam-setup.sh grants the prefix root to the sandbox,
    so a file written under it is one the game can actually read.
    """
    return Path(env.prefix_root) / "renderers"


def active_config_path(
    appid: str | int,
    name: str,
    root: str | Path | None = None,
) -> Path:
    base = Path(root) if root is not None else active_config_root()
    return base / str(appid) / f"{name}.conf"


def renderer_config_path(
    appid: str | int,
    renderer: str,
    root: str | Path | None = None,
) -> Path:
    base = Path(root) if root is not None else config_root()
    suffix = "ini" if renderer == "dxwrapper" else "conf"
    return base / str(appid) / f"{renderer}.{suffix}"


def dxwrapper_backend_path(
    appid: str | int,
    root: str | Path | None = None,
) -> Path:
    base = Path(root) if root is not None else config_root()
    return base / str(appid) / "dxwrapper-dxvk.conf"


def parse_config(text: str) -> dict[str, str]:
    values = {}
    for line in (text or "").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";")):
            continue
        match = LINE_PATTERN.match(line)
        if match:
            values[match.group(1).strip()] = match.group(2).strip()
    return values


def read_config_text(path: str | Path) -> str:
    try:
        return Path(path).read_text(errors="replace")
    except OSError:
        return ""


def parse_config_issues(text: str) -> list[ConfigIssue]:
    """Report repeated keys before normal parsing applies last-value wins."""
    seen: dict[str, tuple[str, int]] = {}
    issues = []
    for line_number, line in enumerate((text or "").splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";")):
            continue
        match = LINE_PATTERN.match(line)
        if not match:
            issues.append(ConfigIssue(
                UNKNOWN,
                "Unrecognized renderer line",
                f"line {line_number}",
                f"Line {line_number} is not a key=value renderer setting. It will be preserved, but WinSteam cannot verify it.",
            ))
            continue
        key = match.group(1).strip()
        value = match.group(2).strip()
        if key in seen:
            previous_value, previous_line = seen[key]
            detail = (
                f"{key} is set on lines {previous_line} and {line_number} "
                f"with values {previous_value!r} and {value!r}. Keep one entry."
            )
            issues.append(ConfigIssue(
                CONFLICT, "Repeated renderer setting", key, detail
            ))
        seen[key] = (value, line_number)
    return issues


def renderer_file_issues(
    appid: str | int,
    renderer: str,
    root: str | Path | None = None,
) -> list[ConfigIssue]:
    path = renderer_config_path(appid, renderer, root)
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return []
    if renderer == "dxwrapper":
        issues = [
            ConfigIssue(issue.severity, issue.category, issue.key,
                        issue.reason)
            for issue in parse_ini_issues(text)
        ]
        issues.extend(parse_config_issues(
            read_config_text(dxwrapper_backend_path(appid, root))
        ))
        return issues
    return parse_config_issues(text)


def read_renderer_config(
    appid: str | int,
    renderer: str,
    root: str | Path | None = None,
) -> dict[str, str]:
    path = renderer_config_path(appid, renderer, root)
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return {}
    if renderer == "dxwrapper":
        values = parse_ini(text) | parse_config(
            read_config_text(dxwrapper_backend_path(appid, root))
        )
    else:
        values = parse_config(text)
    return _migrate_hud_string(values)


# A saved dxvk.hud string is the free-text form of the HUD; the editor has a
# checkbox per element. Both use the same config key, and DXVK keeps only the
# last dxvk.hud line in a file, so a saved string is expanded into the
# per-element keys instead of being dropped or fought over.
HUD_SETTING_KEYS = frozenset({"scale", "opacity"})


def _migrate_hud_string(values: dict[str, str]) -> dict[str, str]:
    legacy = values.pop("dxvk.hud", None)
    if legacy is None:
        return values
    elements: list[str] = []
    for part in legacy.split(","):
        name, separator, setting = part.strip().partition("=")
        name = name.strip()
        if not name:
            continue
        if separator and name in HUD_SETTING_KEYS:
            values.setdefault(f"dxvk.hud.{name}", setting.strip())
            continue
        if name == "1":
            # DXVK expands the shorthand to devinfo and fps.
            elements.extend(("devinfo", "fps"))
        elif name == "full":
            elements.extend(
                option.key.removeprefix("dxvk.hud.")
                for option in RENDERER_OPTIONS
                if option.adapter == "dxvk_hud"
                and option.kind == "bool"
                and option.key != "dxvk.hud.enabled"
            )
        else:
            elements.append(name)
    for element in elements:
        if f"dxvk.hud.{element}" in OPTION_BY_KEY:
            values.setdefault(f"dxvk.hud.{element}", "True")
    return values


def _validate_value(option: RendererOption, value: str) -> str:
    lowered = value.lower()
    if option.kind == "bool":
        if lowered not in TRUE_VALUES | FALSE_VALUES:
            return "Use true or false."
        return ""
    if option.kind == "choice":
        allowed = {choice.lower() for choice in option.choices}
        if lowered not in allowed:
            return "Choose one of: " + ", ".join(option.choices) + "."
        return ""
    if option.kind in {"int", "float"}:
        return _validate_number(option, value)
    return ""


def _validate_number(option: RendererOption, value: str) -> str:
    try:
        number = int(value) if option.kind == "int" else float(value)
    except ValueError:
        return "Enter a whole number." if option.kind == "int" else "Enter a number."
    if option.minimum is not None and number < option.minimum:
        return f"The minimum value is {option.minimum:g}."
    if option.maximum is not None and number > option.maximum:
        return f"The maximum value is {option.maximum:g}."
    return ""


def _option_issues(
    key: str,
    value: str,
    renderer: str,
    sarek: bool,
    environment: Mapping[str, str] | None,
) -> list[ConfigIssue]:
    """Every problem a single renderer-config assignment carries."""
    option = OPTION_BY_KEY.get(key)
    if option is None:
        return [ConfigIssue(
            UNKNOWN,
            "Unknown renderer option",
            key,
            f"{key} is not read by the installed renderer sources. It will be preserved but WinSteam cannot verify it.",
        )]
    if renderer not in option.renderers:
        return [ConfigIssue(
            CONFLICT,
            "Renderer mismatch",
            key,
            f"{key} belongs to {', '.join(sorted(option.renderers))}, not {renderer}.",
        )]
    issues: list[ConfigIssue] = []
    if sarek and not option_supported_by_sarek(option):
        issues.append(ConfigIssue(
            CONFLICT,
            "Sarek limitation",
            key,
            f"{key} depends on functionality that the Sarek D7VK backend does not implement.",
        ))
    if not sarek and option.sarek_only:
        issues.append(ConfigIssue(
            CONFLICT,
            "Sarek-only option",
            key,
            f"{key} is only implemented by DXVK Sarek and is not read by the selected standard renderer.",
        ))
    if not option_supported_by_environment(option, environment, sarek):
        issues.append(ConfigIssue(
            CONFLICT, "Renderer build mismatch", key,
            _environment_mismatch_reason(option, key),
        ))
    invalid = _validate_value(option, value)
    if invalid:
        issues.append(ConfigIssue(
            CONFLICT, "Invalid renderer value", key, invalid
        ))
    issues.extend(_frame_pace_issues(key, value, sarek))
    return issues


def _environment_mismatch_reason(option: RendererOption, key: str) -> str:
    requirements = sorted(option.requires_any_environment)
    if requirements:
        return (
            f"{key} is only read when one of these environment "
            f"switches is enabled: {', '.join(requirements)}."
        )
    blockers = ", ".join(sorted(option.blocked_by_environment))
    return (
        f"{key} is not implemented by the renderer build "
        f"selected through {blockers}."
    )


def _frame_pace_issues(key: str, value: str, sarek: bool) -> list[ConfigIssue]:
    if key != "dxvk.framePace":
        return []
    issues: list[ConfigIssue] = []
    if not re.fullmatch(
        r"(?:max-frame-latency|min-latency|low-latency|low-latency-vrr-[1-9][0-9]*)",
        value,
    ):
        issues.append(ConfigIssue(
            CONFLICT,
            "Invalid renderer value",
            key,
            "Use max-frame-latency, min-latency, low-latency, or low-latency-vrr followed by the refresh rate.",
        ))
    if sarek and value.startswith("low-latency-vrr-"):
        issues.append(ConfigIssue(
            CONFLICT,
            "Sarek limitation",
            key,
            "DXVK Sarek does not implement the VRR-aware frame pacing mode. Use max-frame-latency, min-latency, or low-latency.",
        ))
    return issues


def validate_renderer_config(
    values: Mapping[str, str],
    renderer: str,
    sarek: bool = False,
    environment: Mapping[str, str] | None = None,
) -> list[ConfigIssue]:
    issues = []
    for key, value in values.items():
        issues.extend(
            _option_issues(key, value, renderer, sarek, environment)
        )
    if renderer == "dxwrapper":
        issues.extend(_validate_dxwrapper_combinations(values))
    issues.extend(_validate_shared_renderer_combinations(values))
    return issues


def _validate_shared_renderer_combinations(
    values: Mapping[str, str],
) -> list[ConfigIssue]:
    issues: list[ConfigIssue] = []
    limiter_keys = (
        "dxvk.maxFrameRate",
        "d3d9.maxFrameRate",
        "dxgi.maxFrameRate",
        "dxwrapper.d3d9.LimitPerFrameFPS",
    )
    active_limiters = [
        key for key in limiter_keys
        if key in values and _nonzero_number(values[key])
    ]
    if len(active_limiters) > 1:
        reason = (
            f"{', '.join(active_limiters)} all limit frame rate. Use one "
            "renderer limiter so their waits do not interfere with each other."
        )
        issues.extend(
            ConfigIssue(CONFLICT, "Frame limiter conflict", key, reason)
            for key in active_limiters
        )

    tear_free_keys = (
        "dxvk.tearFree", "dxgi.tearFree", "d3d9.tearFree"
    )
    explicit = {
        key: values[key].strip().lower()
        for key in tear_free_keys
        if key in values and values[key].strip().lower() != "auto"
    }
    if len(set(explicit.values())) > 1:
        keys = ", ".join(explicit)
        reason = (
            f"{keys} request different tear-free behavior. Keep one explicit "
            "value for the active presentation path."
        )
        issues.extend(
            ConfigIssue(CONFLICT, "Presentation conflict", key, reason)
            for key in explicit
        )
    return issues


def _nonzero_number(value: str) -> bool:
    try:
        return float(value) != 0
    except ValueError:
        return False


def _validate_dxwrapper_combinations(
    values: Mapping[str, str],
) -> list[ConfigIssue]:
    return (
        _dxwrapper_pair_issues(values)
        + _dxwrapper_scaling_issues(values)
        + _dxwrapper_presentation_issues(values)
    )


def _dxwrapper_pair_issues(
    values: Mapping[str, str],
) -> list[ConfigIssue]:
    issues = []
    pairs = (
        (
            "dxwrapper.Dd7to9.DdrawCustomWidth",
            "dxwrapper.Dd7to9.DdrawCustomHeight",
            "Custom resolution",
        ),
        (
            "dxwrapper.Dd7to9.DdrawClippedWidth",
            "dxwrapper.Dd7to9.DdrawClippedHeight",
            "Clipped resolution",
        ),
        (
            "dxwrapper.Dd7to9.DdrawOverrideWidth",
            "dxwrapper.Dd7to9.DdrawOverrideHeight",
            "Output resolution",
        ),
        (
            "dxwrapper.d3d9.CustomDisplayWidth",
            "dxwrapper.d3d9.CustomDisplayHeight",
            "Direct3D 9 display resolution",
        ),
    )
    for width, height, label in pairs:
        present = {key for key in (width, height) if key in values}
        if len(present) == 1:
            missing = height if width in present else width
            issues.append(ConfigIssue(
                CONFLICT,
                "Incomplete resolution pair",
                next(iter(present)),
                f"{label} needs both width and height. Add {missing}.",
            ))

    return issues


def _dxwrapper_scaling_issues(
    values: Mapping[str, str],
) -> list[ConfigIssue]:
    issues = []
    custom_keys = {
        "dxwrapper.Dd7to9.DdrawCustomWidth",
        "dxwrapper.Dd7to9.DdrawCustomHeight",
    }
    limit_modes = "dxwrapper.Dd7to9.DdrawLimitDisplayModeCount"
    if custom_keys <= set(values) and not _enabled(values.get(limit_modes, "")):
        issues.append(ConfigIssue(
            CONFLICT,
            "Missing resolution dependency",
            limit_modes,
            "The custom resolution is only offered to the game when Limit Display Mode Count is enabled.",
        ))

    native = "dxwrapper.Dd7to9.DdrawUseNativeResolution"
    override_keys = {
        "dxwrapper.Dd7to9.DdrawOverrideWidth",
        "dxwrapper.Dd7to9.DdrawOverrideHeight",
    }
    if _enabled(values.get(native, "")) and override_keys <= set(values):
        issues.append(ConfigIssue(
            CONFLICT,
            "Conflicting output resolutions",
            native,
            "Use either the monitor's native resolution or an override width and height, not both.",
        ))
    scaling_enabled = (
        _enabled(values.get(native, "")) or override_keys <= set(values)
    )
    for key in (
        "dxwrapper.Dd7to9.DdrawIntegerScalingClamp",
        "dxwrapper.Dd7to9.DdrawMaintainAspectRatio",
    ):
        if _enabled(values.get(key, "")) and not scaling_enabled:
            issues.append(ConfigIssue(
                CONFLICT,
                "Missing scaling dependency",
                key,
                f"{key} needs native-resolution scaling or an output width and height.",
            ))

    return issues


def _dxwrapper_presentation_issues(
    values: Mapping[str, str],
) -> list[ConfigIssue]:
    window_modes = {
        key for key in (
            "dxwrapper.d3d9.EnableWindowMode",
            "dxwrapper.d3d9.FullscreenWindowMode",
        )
        if _enabled(values.get(key, ""))
    }
    issues = []
    exclusive = "dxwrapper.d3d9.ForceExclusiveFullscreen"
    if window_modes and _enabled(values.get(exclusive, "")):
        issues.append(ConfigIssue(
            CONFLICT,
            "Conflicting presentation modes",
            exclusive,
            "Exclusive fullscreen cannot be used with a dxwrapper window mode.",
        ))
    return issues


def validate_renderer_environment(
    values: Mapping[str, str],
    renderer: str,
    environment: Mapping[str, str],
    external_values: Mapping[str, str] | None = None,
) -> list[ConfigIssue]:
    """Find settings expressed twice through environment and config files."""
    external_values = external_values or {}
    issues = _renderer_config_source_issues(
        values, renderer, environment, external_values
    )
    issues.extend(_direct_environment_issues(values, environment))
    if renderer == "dxwrapper":
        issues.extend(_validate_dxwrapper_environment(values, environment))
    issues.extend(_adapter_environment_issues(
        values, renderer, environment
    ))
    return issues


def _renderer_config_source_issues(
    values: Mapping[str, str],
    renderer: str,
    environment: Mapping[str, str],
    external_values: Mapping[str, str],
) -> list[ConfigIssue]:
    issues = []
    dxvk_values = {
        key: value for key, value in values.items()
        if (option := OPTION_BY_KEY.get(key)) and option.adapter == "dxvk"
    }
    if dxvk_values and "DXVK_CONFIG_FILE" in environment:
        issues.append(ConfigIssue(
            CONFLICT,
            "Competing renderer config files",
            "DXVK_CONFIG_FILE",
            "WinSteam already creates the selected renderer config file. A custom DXVK_CONFIG_FILE replaces it, so one set of compatibility options will be ignored.",
        ))
    if dxvk_values and "DXVK_CONFIG" in environment:
        issues.append(ConfigIssue(
            CONFLICT,
            "Duplicate renderer configuration",
            "DXVK_CONFIG",
            "DXVK_CONFIG and the Advanced tab both configure this renderer. Keep each option in one place so launch order does not change the result.",
        ))
    for key in sorted(set(values) & set(external_values)):
        issues.append(ConfigIssue(
            CONFLICT,
            "Duplicate renderer setting",
            key,
            f"{key} is set in both the game's dxvk.conf and WinSteam's {renderer} compatibility file. The WinSteam value currently wins.",
        ))
    return issues


def _direct_environment_issues(
    values: Mapping[str, str],
    environment: Mapping[str, str],
) -> list[ConfigIssue]:
    issues = []
    direct_pairs = {
        "DXVK_FRAME_RATE": {
            "dxvk.maxFrameRate", "d3d9.maxFrameRate", "dxgi.maxFrameRate",
            "dxwrapper.d3d9.LimitPerFrameFPS",
        },
        "DXVK_HDR": {"dxgi.enableHDR"},
        "DXVK_HUD": {"dxwrapper.d3d9.ShowFPSCounter"},
    }
    for env_key, config_keys in direct_pairs.items():
        overlap = sorted(config_keys & set(values))
        if env_key in environment and overlap:
            issues.append(ConfigIssue(
                CONFLICT,
                "Duplicate renderer setting",
                env_key,
                f"{env_key} overlaps {', '.join(overlap)} in the Advanced tab. Keep the setting in one place.",
            ))
    return issues


def _adapter_environment_issues(
    values: Mapping[str, str],
    renderer: str,
    environment: Mapping[str, str],
) -> list[ConfigIssue]:
    issues = []
    # Every option here writes a configuration file or a config string of
    # its own, so the overlap that matters is with the variable that carries
    # that configuration, not with a same-named environment switch.
    family_variables = {
        "vkd3d_flag": "VKD3D_CONFIG",
        "wined3d": "WINE_D3D_CONFIG",
        "vkbasalt": "VKBASALT_CONFIG_FILE",
        "optiscaler": "PROTON_OPTISCALER_CONFIG",
    }
    used = {
        family_variables[option.adapter]
        for key in values
        if (option := OPTION_BY_KEY.get(key)) and option.adapter in family_variables
    }
    family_variable = {
        "vkd3d": "VKD3D_CONFIG",
        "opengl": "WINE_D3D_CONFIG",
    }.get(renderer)
    if family_variable and family_variable in environment and values:
        used.add(family_variable)
    for variable in sorted(used & set(environment)):
        issues.append(ConfigIssue(
            CONFLICT,
            "Duplicate renderer configuration",
            variable,
            f"{variable} is set in Environment Variables and the Advanced tab also writes it. The Advanced tab wins, so the value here is discarded. Keep these options in one place.",
        ))
    return issues


def _validate_dxwrapper_environment(
    values: Mapping[str, str],
    environment: Mapping[str, str],
) -> list[ConfigIssue]:
    issues = []
    integer_key = "dxwrapper.Dd7to9.DdrawIntegerScalingClamp"
    if (
        environment_enabled(environment.get("WINE_FULLSCREEN_INTEGER_SCALING"))
        and _enabled(values.get(integer_key, ""))
    ):
        issues.append(ConfigIssue(
            CONFLICT,
            "Duplicate scaling setting",
            "WINE_FULLSCREEN_INTEGER_SCALING",
            "Wine and dxwrapper are both set to apply integer scaling. Keep it in one layer so the image is not scaled twice.",
        ))

    native = "dxwrapper.Dd7to9.DdrawUseNativeResolution"
    wrapper_scaling = {
        key for key in (
            "dxwrapper.Dd7to9.DdrawOverrideWidth",
            "dxwrapper.Dd7to9.DdrawOverrideHeight",
        )
        if key in values
    }
    if _enabled(values.get(native, "")):
        wrapper_scaling.add(native)
    fsr_enabled = environment_enabled(environment.get("WINE_FULLSCREEN_FSR"))
    if fsr_enabled and wrapper_scaling:
        issues.append(ConfigIssue(
            CONFLICT,
            "Competing resolution scaling",
            "WINE_FULLSCREEN_FSR",
            "Wine fullscreen FSR and dxwrapper output scaling can both resize the same frame. Keep scaling in one layer to avoid double scaling and incorrect mouse coordinates.",
        ))
    return issues


def write_renderer_config(
    appid: str | int,
    renderer: str,
    values: Mapping[str, str],
    root: str | Path | None = None,
) -> Path:
    """Save a game's settings for one renderer, and return where they go.

    A profile with nothing in it has no file. Every Play saves, so writing
    the two header lines regardless would leave a renderers/<appid>/
    directory that says nothing for every game ever started. A profile
    that has just lost its last setting loses its file with it: left behind,
    the file would go on saying what the editor no longer shows.

    A profile that is there but cannot be read raises OSError: rewritten
    from nothing, it would lose the lines it keeps, or its file.
    """
    path = renderer_config_path(appid, renderer, root)
    if renderer == "dxwrapper":
        backend = dxwrapper_backend_path(appid, root)
        _refuse_unreadable(path, backend)
        if not values:
            _discard_empty_profile(path, backend)
            return path
        path.parent.mkdir(parents=True, exist_ok=True)
        wrapper_values = {
            key: value for key, value in values.items()
            if key.startswith("dxwrapper.")
        }
        backend_values = {
            key: value for key, value in values.items()
            if not key.startswith("dxwrapper.")
        }
        _atomic_write(path, render_ini(wrapper_values))
        lines = [
            "# dxvk backend settings for the dxwrapper renderer",
            *(f"{key} = {value}" for key, value in backend_values.items()),
        ]
        _atomic_write(backend, "\n".join(lines).rstrip() + "\n")
        return path
    try:
        original_lines = path.read_text(errors="replace").splitlines()
    except FileNotFoundError:
        original_lines = []
    unparsed = [
        line for line in original_lines
        if line.strip()
        and not line.lstrip().startswith(("#", ";"))
        and not LINE_PATTERN.match(line)
    ]
    if not values and not unparsed:
        _discard_empty_profile(path)
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# per-game renderer settings managed by winsteam",
        f"# renderer: {renderer}",
    ]
    lines.extend(f"{key} = {value}" for key, value in values.items())
    lines.extend(unparsed)
    _atomic_write(path, "\n".join(lines).rstrip() + "\n")
    return path


def _refuse_unreadable(*paths: Path) -> None:
    """Raise OSError for a profile file that is there but cannot be read.
    The editor shows such a file as empty, so a save would replace it with
    the editor's values, or remove it."""
    for path in paths:
        try:
            with path.open("rb"):
                pass
        except FileNotFoundError:
            pass


def _discard_empty_profile(*paths: Path) -> None:
    """Remove the files of a profile that holds nothing, and the game's
    directory when that leaves it empty."""
    for path in paths:
        try:
            path.unlink()
        except OSError:
            pass
    try:
        paths[0].parent.rmdir()
    except OSError:
        pass        # other profiles are still in it, or it was never made


def _bool_word(option: RendererOption, value: str) -> str:
    """A checkbox writes true/false; every other kind writes what was typed."""
    if option.kind != "bool":
        return value
    return "true" if _enabled(value) else "false"


def _enabled(value: str) -> bool:
    return value.strip().lower() in TRUE_VALUES


def supported_renderer_values(
    values: Mapping[str, str],
    renderer: str,
    sarek: bool = False,
    selected_environment: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Only the settings this renderer, DXVK build and environment can read.

    One definition of "supported", used by the editor to decide what it is
    willing to keep and by activation to decide what it is willing to write.
    When those two disagree, a setting the user cannot see is still reaching
    the game, which is the failure this exists to prevent.
    """
    supported = {}
    for key, value in values.items():
        option = OPTION_BY_KEY.get(key)
        if option is None or renderer not in option.renderers:
            continue
        if sarek and not option_supported_by_sarek(option):
            continue
        if not sarek and option.sarek_only:
            continue
        if not option_supported_by_environment(
            option, selected_environment, sarek
        ):
            continue
        supported[key] = value
    return supported


def _discard_stale(path: Path) -> None:
    """Remove a materialized file nothing points at any more.

    Leaving it behind is how a game ends up reading a configuration the editor
    stopped showing: the file still says one thing while the environment no
    longer names it.
    """
    try:
        path.unlink()
    except OSError:
        pass


@dataclass
class _AdapterOutput:
    """The per-adapter line lists an activation run accumulates."""

    dxvk_lines: list[str] = field(default_factory=list)
    vkd3d_flags: list[str] = field(default_factory=list)
    wined3d_values: list[str] = field(default_factory=list)
    hud_elements: list[str] = field(default_factory=list)
    hud_settings: list[str] = field(default_factory=list)
    vkbasalt_lines: list[str] = field(default_factory=list)
    vksumi_lines: list[str] = field(default_factory=list)
    optiscaler_parts: list[str] = field(default_factory=list)


def _route_config_adapter(key, value, option, out: "_AdapterOutput") -> None:
    """Append one supported option to the line list its adapter owns."""
    if option.adapter == "dxvk":
        out.dxvk_lines.append(f"{key} = {value}")
    elif option.adapter == "vkd3d_flag" and _enabled(value):
        out.vkd3d_flags.append(key.removeprefix("vkd3d."))
    elif option.adapter == "wined3d":
        name = key.removeprefix("wined3d.")
        if option.kind == "bool":
            adapted = "0x1" if _enabled(value) else "0x0"
        else:
            adapted = value
        out.wined3d_values.append(f"{name}={adapted}")
    elif option.adapter == "dxvk_hud":
        name = key.removeprefix("dxvk.hud.")
        if option.kind != "bool":
            out.hud_settings.append(f"{name}={value}")
        elif _enabled(value):
            out.hud_elements.append(name)
    elif option.adapter == "vkbasalt":
        name = key.removeprefix("vkbasalt.")
        out.vkbasalt_lines.append(f"{name} = {_bool_word(option, value)}")
    elif option.adapter == "vksumi":
        name = key.removeprefix("vksumi.")
        out.vksumi_lines.append(f"{name} = {_bool_word(option, value)}")
    elif option.adapter == "optiscaler":
        name = key.removeprefix("optiscaler.")
        out.optiscaler_parts.append(f"{name}={_bool_word(option, value)}")


@dataclass(frozen=True)
class ConfigRoots:
    """Where activation reads from and writes to.

    game    the game's install dir, for its own bundled dxvk.conf
    source  where the saved per-game config lives (default: config_root)
    active  where the materialized active files go (default: source, or the
            sandbox-readable active_config_root)
    """

    game: str | Path | None = None
    source: str | Path | None = None
    active: str | Path | None = None


def write_active_renderer_config(
    appid: str | int,
    renderer: str,
    roots: ConfigRoots = ConfigRoots(),
    sarek: bool = False,
    selected_environment: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Materialize the selected config and return renderer environment values."""
    game_root = roots.game
    root = roots.source
    # An explicit source means "keep everything under here", which is what a
    # caller wanting a self-contained tree asks for. Only the default case
    # goes looking for somewhere the sandbox can read.
    active_root = roots.active if roots.active is not None else (
        root if root is not None else active_config_root())
    supported = supported_renderer_values(
        read_renderer_config(appid, renderer, root),
        renderer,
        sarek,
        selected_environment,
    )
    environment: dict[str, str] = {}
    out = _AdapterOutput()

    external = Path(game_root) / "dxvk.conf" if game_root else None
    if renderer in {
        "d7vk", "dxwrapper", "d3d8", "d3d9", "dxvk"
    } and external and external.is_file():
        out.dxvk_lines.extend(read_config_text(external).splitlines())

    for key, value in supported.items():
        _route_config_adapter(key, value, OPTION_BY_KEY[key], out)

    if out.hud_elements or out.hud_settings:
        # DXVK reads DXVK_HUD in place of any dxvk.hud line, and the two use
        # the same syntax, so the chosen elements are written straight into the
        # variable. WinSteam appends this after the game's own environment, so
        # it replaces the plain DXVK_HUD=1 the switch sets. Nothing is written
        # when nothing was chosen, which leaves that switch to mean what DXVK
        # says it means: devinfo and fps.
        # scale or opacity with no elements would draw an empty overlay, so
        # DXVK's own "1" shorthand stands in for the default pair.
        environment["DXVK_HUD"] = ",".join(
            (out.hud_elements or ["1"]) + out.hud_settings
        )

    # An active file beside the saved settings is out of the game's reach
    # and stale by definition, so it goes.
    for name in ("active-dxvk", "active-vkbasalt", "active-vksumi"):
        legacy = renderer_config_path(appid, name, root)
        if legacy != active_config_path(appid, name, active_root):
            _discard_stale(legacy)

    # Each layer only reads a file. Writing a per-game one and pointing the
    # variable at it keeps these settings out of the user's own config, which
    # every other game would inherit.
    def materialize(name, lines, variable):
        active = active_config_path(appid, name, active_root)
        if lines:
            _atomic_write(active, "\n".join(lines).rstrip() + "\n")
            environment[variable] = str(active)
        else:
            _discard_stale(active)

    materialize("active-dxvk", out.dxvk_lines, "DXVK_CONFIG_FILE")
    if out.vkd3d_flags:
        environment["VKD3D_CONFIG"] = ",".join(out.vkd3d_flags)
    if out.wined3d_values:
        environment["WINE_D3D_CONFIG"] = ",".join(out.wined3d_values)
    materialize("active-vkbasalt", out.vkbasalt_lines, "VKBASALT_CONFIG_FILE")
    materialize("active-vksumi", out.vksumi_lines, "VKSUMI_CONFIG_FILE")
    if out.optiscaler_parts:
        # protonfixes edits OptiScaler.ini inside the prefix from this string,
        # and ignores any option the shipped ini does not already have.
        environment["PROTON_OPTISCALER_CONFIG"] = ";".join(out.optiscaler_parts)
    return environment
