"""Read, validate, and activate per-game renderer compatibility files."""

from dataclasses import dataclass
import os
from pathlib import Path
import re
import tempfile
from collections.abc import Mapping

from winsteam_dxwrapper import (
    FALSE_VALUES,
    TRUE_VALUES,
    parse_ini,
    parse_ini_issues,
    render_ini,
)
from winsteam_renderer_options import (
    OPTION_BY_KEY,
    Renderer,
    RendererOption,
    option_supported_by_sarek,
    option_supported_by_environment,
)


@dataclass(frozen=True)
class ConfigIssue:
    severity: str
    category: str
    key: str
    reason: str


LINE_PATTERN = re.compile(r"^\s*([^#;][^=]*?)\s*=\s*(.*?)\s*$")
def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            delete=False,
        ) as output:
            temporary = Path(output.name)
            output.write(text)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def config_root() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "winsteam" / "renderers"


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
    seen = {}
    issues = []
    for line_number, line in enumerate((text or "").splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";")):
            continue
        match = LINE_PATTERN.match(line)
        if not match:
            issues.append(ConfigIssue(
                "unknown",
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
                "conflict", "Repeated renderer setting", key, detail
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
            ConfigIssue(
                "unknown" if issue.category.startswith("Unrecognized") else "conflict",
                issue.category,
                issue.key,
                issue.reason,
            )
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
        return parse_ini(text) | parse_config(
            read_config_text(dxwrapper_backend_path(appid, root))
        )
    return parse_config(text)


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
        try:
            number = int(value) if option.kind == "int" else float(value)
        except ValueError:
            return "Enter a whole number." if option.kind == "int" else "Enter a number."
        if option.minimum is not None and number < option.minimum:
            return f"The minimum value is {option.minimum:g}."
        if option.maximum is not None and number > option.maximum:
            return f"The maximum value is {option.maximum:g}."
    return ""


def validate_renderer_config(
    values: Mapping[str, str],
    renderer: Renderer | str,
    sarek: bool = False,
    environment: Mapping[str, str] | None = None,
) -> list[ConfigIssue]:
    issues = []
    for key, value in values.items():
        option = OPTION_BY_KEY.get(key)
        if option is None:
            issues.append(ConfigIssue(
                "unknown",
                "Unknown renderer option",
                key,
                f"{key} is not read by the installed renderer sources. It will be preserved but WinSteam cannot verify it.",
            ))
            continue
        if renderer not in option.renderers:
            issues.append(ConfigIssue(
                "conflict",
                "Renderer mismatch",
                key,
                f"{key} belongs to {', '.join(sorted(option.renderers))}, not {renderer}.",
            ))
            continue
        if sarek and not option_supported_by_sarek(option):
            issues.append(ConfigIssue(
                "conflict",
                "Sarek limitation",
                key,
                f"{key} depends on functionality that the Sarek D7VK backend does not implement.",
            ))
        if not sarek and option.sarek_only:
            issues.append(ConfigIssue(
                "conflict",
                "Sarek-only option",
                key,
                f"{key} is only implemented by DXVK Sarek and is not read by the selected standard renderer.",
            ))
        if not option_supported_by_environment(option, environment, sarek):
            requirements = sorted(option.requires_any_environment)
            if requirements:
                reason = (
                    f"{key} is only read when one of these environment "
                    f"switches is enabled: {', '.join(requirements)}."
                )
            else:
                blockers = ", ".join(sorted(
                    option.blocked_by_environment
                ))
                reason = (
                    f"{key} is not implemented by the renderer build "
                    f"selected through {blockers}."
                )
            issues.append(ConfigIssue(
                "conflict", "Renderer build mismatch", key, reason
            ))
        invalid = _validate_value(option, value)
        if invalid:
            issues.append(ConfigIssue(
                "conflict", "Invalid renderer value", key, invalid
            ))
        if key == "dxvk.framePace" and not re.fullmatch(
            r"(?:max-frame-latency|min-latency|low-latency|low-latency-vrr-[1-9][0-9]*)",
            value,
        ):
            issues.append(ConfigIssue(
                "conflict",
                "Invalid renderer value",
                key,
                "Use max-frame-latency, min-latency, low-latency, or low-latency-vrr followed by the refresh rate.",
            ))
        if sarek and key == "dxvk.framePace" and value.startswith(
            "low-latency-vrr-"
        ):
            issues.append(ConfigIssue(
                "conflict",
                "Sarek limitation",
                key,
                "DXVK Sarek does not implement the VRR-aware frame pacing mode. Use max-frame-latency, min-latency, or low-latency.",
            ))
    if renderer == "dxwrapper":
        issues.extend(_validate_dxwrapper_combinations(values))
    issues.extend(_validate_shared_renderer_combinations(values))
    return issues


def _validate_shared_renderer_combinations(
    values: Mapping[str, str],
) -> list[ConfigIssue]:
    issues = []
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
            ConfigIssue("conflict", "Frame limiter conflict", key, reason)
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
            ConfigIssue("conflict", "Presentation conflict", key, reason)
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
                "conflict",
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
            "conflict",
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
            "conflict",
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
                "conflict",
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
            "conflict",
            "Conflicting presentation modes",
            exclusive,
            "Exclusive fullscreen cannot be used with a dxwrapper window mode.",
        ))
    return issues


def validate_renderer_environment(
    values: Mapping[str, str],
    renderer: Renderer | str,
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
    renderer: Renderer | str,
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
            "conflict",
            "Competing renderer config files",
            "DXVK_CONFIG_FILE",
            "WinSteam already creates the selected renderer config file. A custom DXVK_CONFIG_FILE replaces it, so one set of compatibility options will be ignored.",
        ))
    if dxvk_values and "DXVK_CONFIG" in environment:
        issues.append(ConfigIssue(
            "conflict",
            "Duplicate renderer configuration",
            "DXVK_CONFIG",
            "DXVK_CONFIG and the Advanced tab both configure this renderer. Keep each option in one place so launch order does not change the result.",
        ))
    for key in sorted(set(values) & set(external_values)):
        issues.append(ConfigIssue(
            "conflict",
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
        "DXVK_HUD": {"dxvk.hud", "dxwrapper.d3d9.ShowFPSCounter"},
    }
    for env_key, config_keys in direct_pairs.items():
        overlap = sorted(config_keys & set(values))
        if env_key in environment and overlap:
            issues.append(ConfigIssue(
                "conflict",
                "Duplicate renderer setting",
                env_key,
                f"{env_key} overlaps {', '.join(overlap)} in the Advanced tab. Keep the setting in one place.",
            ))
    return issues


def _adapter_environment_issues(
    values: Mapping[str, str],
    renderer: Renderer | str,
    environment: Mapping[str, str],
) -> list[ConfigIssue]:
    issues = []
    for key in values:
        option = OPTION_BY_KEY.get(key)
        if option and option.adapter == "env" and key in environment:
            issues.append(ConfigIssue(
                "conflict",
                "Duplicate renderer setting",
                key,
                f"{key} is set in both Environment Variables and the Advanced tab. Keep one copy.",
            ))
    family_variable = {
        "vkd3d": "VKD3D_CONFIG",
        "opengl": "WINE_D3D_CONFIG",
    }.get(renderer)
    if family_variable in environment and values:
        issues.append(ConfigIssue(
            "conflict",
            "Duplicate renderer configuration",
            family_variable,
            f"{family_variable} and the Advanced tab both configure {renderer}. Keep these options in one place.",
        ))
    return issues


def _validate_dxwrapper_environment(
    values: Mapping[str, str],
    environment: Mapping[str, str],
) -> list[ConfigIssue]:
    issues = []
    integer_key = "dxwrapper.Dd7to9.DdrawIntegerScalingClamp"
    if (
        _environment_enabled(environment.get("WINE_FULLSCREEN_INTEGER_SCALING"))
        and _enabled(values.get(integer_key, ""))
    ):
        issues.append(ConfigIssue(
            "conflict",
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
    fsr_enabled = _environment_enabled(environment.get("WINE_FULLSCREEN_FSR"))
    if fsr_enabled and wrapper_scaling:
        issues.append(ConfigIssue(
            "conflict",
            "Competing resolution scaling",
            "WINE_FULLSCREEN_FSR",
            "Wine fullscreen FSR and dxwrapper output scaling can both resize the same frame. Keep scaling in one layer to avoid double scaling and incorrect mouse coordinates.",
        ))
    return issues


def _environment_enabled(value: str | None) -> bool:
    return bool(value) and value.strip().lower() not in {
        "0", "false", "no", "off", "disable", "disabled", "none"
    }


def write_renderer_config(
    appid: str | int,
    renderer: Renderer | str,
    values: Mapping[str, str],
    root: str | Path | None = None,
) -> Path:
    path = renderer_config_path(appid, renderer, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    if renderer == "dxwrapper":
        wrapper_values = {
            key: value for key, value in values.items()
            if key.startswith("dxwrapper.")
        }
        backend_values = {
            key: value for key, value in values.items()
            if not key.startswith("dxwrapper.")
        }
        _atomic_write(path, render_ini(wrapper_values))
        backend = dxwrapper_backend_path(appid, root)
        lines = [
            "# dxvk backend settings for the dxwrapper renderer",
            *(f"{key} = {value}" for key, value in backend_values.items()),
        ]
        _atomic_write(backend, "\n".join(lines).rstrip() + "\n")
        return path
    try:
        original_lines = path.read_text(errors="replace").splitlines()
    except OSError:
        original_lines = []
    unparsed = [
        line for line in original_lines
        if line.strip()
        and not line.lstrip().startswith(("#", ";"))
        and not LINE_PATTERN.match(line)
    ]
    lines = [
        "# per-game renderer settings managed by winsteam",
        f"# renderer: {renderer}",
    ]
    lines.extend(f"{key} = {value}" for key, value in values.items())
    lines.extend(unparsed)
    _atomic_write(path, "\n".join(lines).rstrip() + "\n")
    return path


def _enabled(value: str) -> bool:
    return value.strip().lower() in TRUE_VALUES


def activation_environment(
    appid: str | int,
    renderer: Renderer | str,
    game_root: str | Path | None = None,
    root: str | Path | None = None,
    sarek: bool = False,
    selected_environment: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Materialize the selected config and return renderer environment values."""
    values = read_renderer_config(appid, renderer, root)
    environment = {}
    dxvk_lines = []
    vkd3d_flags = []
    wined3d_values = []

    external = Path(game_root) / "dxvk.conf" if game_root else None
    if renderer in {
        "d7vk", "dxwrapper", "d3d8", "d3d9", "dxvk"
    } and external and external.is_file():
        dxvk_lines.extend(read_config_text(external).splitlines())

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
        if option.adapter == "dxvk":
            dxvk_lines.append(f"{key} = {value}")
        elif option.adapter == "vkd3d_flag" and _enabled(value):
            vkd3d_flags.append(key.removeprefix("vkd3d."))
        elif option.adapter == "wined3d":
            name = key.removeprefix("wined3d.")
            adapted = "0x1" if option.kind == "bool" and _enabled(value) else value
            if option.kind == "bool" and not _enabled(value):
                adapted = "0x0"
            wined3d_values.append(f"{name}={adapted}")
        elif option.adapter == "env":
            environment[key] = "1" if option.kind == "bool" and _enabled(value) else value

    if dxvk_lines:
        active = renderer_config_path(appid, "active-dxvk", root)
        active.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(active, "\n".join(dxvk_lines).rstrip() + "\n")
        environment["DXVK_CONFIG_FILE"] = str(active)
    if vkd3d_flags:
        environment["VKD3D_CONFIG"] = ",".join(vkd3d_flags)
    if wined3d_values:
        environment["WINE_D3D_CONFIG"] = ",".join(wined3d_values)
    return environment
