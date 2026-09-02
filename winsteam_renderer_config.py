"""Read, validate, and activate per-game renderer compatibility files."""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import tempfile
from collections.abc import Mapping

from winsteam_env import env
from winsteam_renderer_options import (
    OPTION_BY_KEY,
    Renderer,
    RendererOption,
    option_supported_by_sarek,
)


@dataclass(frozen=True)
class ConfigIssue:
    severity: str
    category: str
    key: str
    reason: str


LINE_PATTERN = re.compile(r"^\s*([^#;][^=]*?)\s*=\s*(.*?)\s*$")
TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
FALSE_VALUES = frozenset({"0", "false", "no", "off"})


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
    return base / str(appid) / f"{renderer}.conf"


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
        return parse_config_issues(path.read_text(errors="replace"))
    except OSError:
        return []


def read_renderer_config(
    appid: str | int,
    renderer: str,
    root: str | Path | None = None,
) -> dict[str, str]:
    path = renderer_config_path(appid, renderer, root)
    try:
        return parse_config(path.read_text(errors="replace"))
    except OSError:
        return {}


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
        invalid = _validate_value(option, value)
        if invalid:
            issues.append(ConfigIssue(
                "conflict", "Invalid renderer value", key, invalid
            ))
    return issues


def validate_renderer_environment(
    values: Mapping[str, str],
    renderer: Renderer | str,
    environment: Mapping[str, str],
    external_values: Mapping[str, str] | None = None,
) -> list[ConfigIssue]:
    """Find settings expressed twice through environment and config files."""
    issues = []
    external_values = external_values or {}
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
            "DXVK_CONFIG and the Compatibility tab both configure this renderer. Keep each option in one place so launch order does not change the result.",
        ))
    for key in sorted(set(values) & set(external_values)):
        issues.append(ConfigIssue(
            "conflict",
            "Duplicate renderer setting",
            key,
            f"{key} is set in both the game's dxvk.conf and WinSteam's {renderer} compatibility file. The WinSteam value currently wins.",
        ))

    direct_pairs = {
        "DXVK_FRAME_RATE": {
            "dxvk.maxFrameRate", "d3d9.maxFrameRate", "dxgi.maxFrameRate"
        },
        "DXVK_HDR": {"dxgi.enableHDR"},
    }
    for env_key, config_keys in direct_pairs.items():
        overlap = sorted(config_keys & set(values))
        if env_key in environment and overlap:
            issues.append(ConfigIssue(
                "conflict",
                "Duplicate renderer setting",
                env_key,
                f"{env_key} overlaps {', '.join(overlap)} in the Compatibility tab. Keep the setting in one place.",
            ))

    for key, value in values.items():
        option = OPTION_BY_KEY.get(key)
        if option and option.adapter == "env" and key in environment:
            issues.append(ConfigIssue(
                "conflict",
                "Duplicate renderer setting",
                key,
                f"{key} is set in both Environment Variables and the Compatibility tab. Keep one copy.",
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
            f"{family_variable} and the Compatibility tab both configure {renderer}. Keep these options in one place.",
        ))
    return issues


def write_renderer_config(
    appid: str | int,
    renderer: Renderer | str,
    values: Mapping[str, str],
    root: str | Path | None = None,
) -> Path:
    path = renderer_config_path(appid, renderer, root)
    path.parent.mkdir(parents=True, exist_ok=True)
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
) -> dict[str, str]:
    """Materialize the selected config and return renderer environment values."""
    values = read_renderer_config(appid, renderer, root)
    _sync_game_options(appid, renderer, values, root)
    environment = {}
    dxvk_lines = []
    vkd3d_flags = []
    wined3d_values = []

    external = Path(game_root) / "dxvk.conf" if game_root else None
    if renderer in {"d7vk", "d3d9", "dxvk"} and external and external.is_file():
        dxvk_lines.extend(read_config_text(external).splitlines())

    for key, value in values.items():
        option = OPTION_BY_KEY.get(key)
        if option is None or renderer not in option.renderers:
            continue
        if sarek and not option_supported_by_sarek(option):
            continue
        if not sarek and option.sarek_only:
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


def _tlj_preferences(prefix: str | Path | None = None) -> Path:
    if prefix is None:
        prefix = env.prefix
    return (
        Path(prefix) / "drive_c" / "users" / "steamuser" / "AppData"
        / "Roaming" / "The Longest Journey" / "Preferences.ini"
    )


def _set_ini_value(
    path: Path, section: str, key: str, value: str
) -> None:
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        lines = []
    section_line = f"[{section}]"
    start = next(
        (index for index, line in enumerate(lines)
         if line.strip().lower() == section_line.lower()),
        None,
    )
    if start is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines.extend((section_line, f"{key}={value}"))
    else:
        end = next(
            (index for index in range(start + 1, len(lines))
             if lines[index].strip().startswith("[")),
            len(lines),
        )
        found = next(
            (index for index in range(start + 1, end)
             if lines[index].partition("=")[0].strip().lower() == key.lower()),
            None,
        )
        if found is None:
            lines.insert(end, f"{key}={value}")
        else:
            lines[found] = f"{key}={value}"
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(path, "\n".join(lines).rstrip() + "\n")


def _remove_ini_value(path: Path, section: str, key: str) -> None:
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return
    in_section = False
    kept = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("["):
            in_section = stripped.lower() == f"[{section}]".lower()
        if in_section and line.partition("=")[0].strip().lower() == key.lower():
            continue
        kept.append(line)
    _atomic_write(path, "\n".join(kept).rstrip() + "\n")


def _read_ini_value(path: Path, section: str, key: str) -> str | None:
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return None
    in_section = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("["):
            in_section = stripped.lower() == f"[{section}]".lower()
        elif in_section:
            name, separator, value = line.partition("=")
            if separator and name.strip().lower() == key.lower():
                return value.strip()
    return None


def _sync_game_options(
    appid: str | int,
    renderer: Renderer | str,
    values: Mapping[str, str],
    root: str | Path | None = None,
    prefix: str | Path | None = None,
) -> None:
    if str(appid) != "6310":
        return
    state_path = renderer_config_path(appid, "game-state", root).with_suffix(
        ".json"
    )
    preferences = _tlj_preferences(prefix)
    enabled = (
        renderer == "d7vk"
        and _enabled(values.get("winsteam.startWindowed", "false"))
    )
    if enabled:
        if not state_path.exists():
            original = _read_ini_value(
                preferences, "DirectX", "bool_StartFullscreen"
            )
            state_path.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write(
                state_path, json.dumps({"original": original}) + "\n"
            )
        _set_ini_value(
            preferences, "DirectX", "bool_StartFullscreen", "0"
        )
        return
    try:
        original = json.loads(state_path.read_text()).get("original")
    except (OSError, ValueError, TypeError):
        return
    if original is None:
        _remove_ini_value(preferences, "DirectX", "bool_StartFullscreen")
    else:
        _set_ini_value(
            preferences, "DirectX", "bool_StartFullscreen", str(original)
        )
    state_path.unlink(missing_ok=True)
