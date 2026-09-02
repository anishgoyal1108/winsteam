"""Read, validate, and activate per-game renderer compatibility files."""

from dataclasses import dataclass
import os
from pathlib import Path
import re

from winsteam_renderer_options import OPTION_BY_KEY, RendererOption


@dataclass(frozen=True)
class ConfigIssue:
    severity: str
    category: str
    key: str
    reason: str


LINE_PATTERN = re.compile(r"^\s*([^#;][^=]*?)\s*=\s*(.*?)\s*$")
TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
FALSE_VALUES = frozenset({"0", "false", "no", "off"})


def config_root():
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "winsteam" / "renderers"


def renderer_config_path(appid, renderer, root=None):
    base = Path(root) if root is not None else config_root()
    return base / str(appid) / f"{renderer}.conf"


def parse_config(text):
    values = {}
    for line_number, line in enumerate((text or "").splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";")):
            continue
        match = LINE_PATTERN.match(line)
        if match:
            values[match.group(1).strip()] = match.group(2).strip()
        else:
            values[f"<line {line_number}>"] = stripped
    return values


def read_renderer_config(appid, renderer, root=None):
    path = renderer_config_path(appid, renderer, root)
    try:
        return parse_config(path.read_text(errors="replace"))
    except OSError:
        return {}


def _validate_value(option: RendererOption, value: str):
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


def validate_renderer_config(values, renderer, sarek=False):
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
        if sarek and not option.sarek_supported:
            issues.append(ConfigIssue(
                "conflict",
                "Sarek limitation",
                key,
                f"{key} depends on functionality that the Sarek D7VK backend does not implement.",
            ))
        invalid = _validate_value(option, value)
        if invalid:
            issues.append(ConfigIssue(
                "conflict", "Invalid renderer value", key, invalid
            ))
    return issues


def write_renderer_config(appid, renderer, values, root=None):
    path = renderer_config_path(appid, renderer, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# per-game renderer settings managed by winsteam",
        f"# renderer: {renderer}",
    ]
    lines.extend(f"{key} = {value}" for key, value in values.items())
    path.write_text("\n".join(lines).rstrip() + "\n")
    return path


def _enabled(value):
    return value.strip().lower() in TRUE_VALUES


def activation_environment(
    appid,
    renderer,
    game_root=None,
    root=None,
    sarek=False,
):
    """Materialize the selected config and return renderer environment values."""
    values = read_renderer_config(appid, renderer, root)
    environment = {}
    dxvk_lines = []
    vkd3d_flags = []
    wined3d_values = []

    external = Path(game_root) / "dxvk.conf" if game_root else None
    if renderer in {"d7vk", "d3d9", "dxvk"} and external and external.is_file():
        try:
            dxvk_lines.extend(external.read_text(errors="replace").splitlines())
        except OSError:
            pass

    for key, value in values.items():
        option = OPTION_BY_KEY.get(key)
        if option is None or renderer not in option.renderers:
            continue
        if sarek and not option.sarek_supported:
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
        active.write_text("\n".join(dxvk_lines).rstrip() + "\n")
        environment["DXVK_CONFIG_FILE"] = str(active)
    if vkd3d_flags:
        environment["VKD3D_CONFIG"] = ",".join(vkd3d_flags)
    if wined3d_values:
        environment["WINE_D3D_CONFIG"] = ",".join(wined3d_values)
    return environment
