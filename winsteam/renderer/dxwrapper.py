"""Install and stage dxwrapper without overwriting game-owned files."""

from collections import defaultdict
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import sys

from winsteam.env import env
from winsteam.severity import CONFLICT, UNKNOWN, ConfigIssue
from winsteam.atomicfile import atomic_write
from winsteam.pinned_archive import (
    PinnedSource,
    archive_unpacked,
    ensure_pinned_archive,
    runtime_command,
)

VERSION = "v1.7.8400.25"
ARCHIVE_URL = (
    "https://github.com/elishacloud/dxwrapper/releases/download/"
    f"{VERSION}/dxwrapper.zip"
)
ARCHIVE_SHA256 = "b66bfb085efa256aeca5e5b48ed44a05b62d9d8ee99a0e518ad26be7c4d37058"
MAX_ARCHIVE_SIZE = 64 * 1024 * 1024
ARCHIVE_MEMBERS = {
    "dxwrapper.dll": "dxwrapper.dll",
    "Stub/ddraw.dll": "ddraw.dll",
    "Stub/d3d8.dll": "d3d8.dll",
    "License.txt": "License.txt",
}
MARKER_NAME = ".winsteam-dxwrapper.json"
# Conversion switches decided by the mode, so they are dropped on both parse and render.
MANAGED_COMPATIBILITY_KEYS = frozenset({
    "Dd7to9", "D3d8to9", "EnableD3d9Wrapper",
})
MANAGED_NAMES = frozenset({
    "ddraw.dll", "d3d8.dll", "d3d9.dll", "dxwrapper.dll", "dxwrapper.ini",
})
FALSE_VALUES = frozenset({"0", "false", "no", "off"})
TRUE_VALUES = frozenset({"1", "true", "yes", "on"})


@dataclass(frozen=True)
class DxvkSelection:
    """One DXVK build used consistently across a renderer chain."""

    tool_dir: str | Path
    sarek: bool = False
    low_latency: bool = False


def runtime_root(root: str | Path | None = None) -> Path:
    base = Path(root) if root is not None else env.cache
    return base / "dxwrapper" / VERSION


def runtime_ready(root: str | Path | None = None) -> bool:
    return archive_unpacked(ARCHIVE_MEMBERS, runtime_root(root))


def install_runtime(root: str | Path | None = None) -> Path:
    """Download one pinned dxwrapper release and verify it before extraction."""
    source = PinnedSource(
        ARCHIVE_URL, "github.com", ARCHIVE_SHA256, MAX_ARCHIVE_SIZE,
        "dxwrapper", "WinSteam dxwrapper installer",
    )
    return ensure_pinned_archive(source, ARCHIVE_MEMBERS, runtime_root(root))


def _config_key(section: str, name: str) -> str:
    return f"dxwrapper.{section}.{name}"


def _ini_lines(
    text: str,
) -> "Iterator[tuple[int, str, str | None, str]]":
    """Yield (line, section, name, value) per INI line; name is None for a non-setting line."""
    section = ""
    for line_number, line in enumerate((text or "").splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith((";", "#")):
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1].strip()
            continue
        name, separator, value = line.partition("=")
        if separator and section:
            yield line_number, section, name.strip(), value.strip()
        else:
            yield line_number, section, None, ""


def parse_ini(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for _line_number, section, name, value in _ini_lines(text):
        if name is None:
            continue
        if section == "Compatibility" and name in MANAGED_COMPATIBILITY_KEYS:
            continue
        values[_config_key(section, name)] = value
    return values


def parse_ini_issues(text: str) -> list[ConfigIssue]:
    seen: dict[str, tuple[str, int]] = {}
    issues: list[ConfigIssue] = []
    for line_number, section, name, value in _ini_lines(text):
        if name is None:
            issues.append(ConfigIssue(
                UNKNOWN,
                "Unrecognized dxwrapper line",
                f"line {line_number}",
                f"Line {line_number} is not inside an INI section with a key=value setting.",
            ))
            continue
        key = _config_key(section, name)
        if key in seen:
            previous_value, previous_line = seen[key]
            issues.append(ConfigIssue(
                CONFLICT,
                "Repeated dxwrapper setting",
                key,
                f"{key} is set on lines {previous_line} and {line_number} with values {previous_value!r} and {value!r}.",
            ))
        seen[key] = (value, line_number)
    return issues


def _ini_value(value: str) -> str:
    """One normalised INI value; raises ValueError for a line break or a leading "["."""
    text = value.strip()
    if any(character in value for character in "\r\n"):
        raise ValueError("a dxwrapper value cannot contain a line break")
    if text.startswith("["):
        raise ValueError("a dxwrapper value cannot start with '['")
    lowered = text.lower()
    if lowered in TRUE_VALUES:
        return "1"
    if lowered in FALSE_VALUES:
        return "0"
    return text


def render_ini(values: Mapping[str, str], mode: str | None = None) -> str:
    sections: dict[str, list[tuple[str, str]]] = defaultdict(list)
    if mode == "ddraw":
        sections["Compatibility"].append(("Dd7to9", "1"))
    elif mode == "d3d8":
        sections["Compatibility"].append(("D3d8to9", "1"))
    if mode in {"ddraw", "d3d8"}:
        # The D3D9 API hook replaces Direct3DCreate9 before Steam can wrap it, so it stays off.
        sections["Compatibility"].append(("EnableD3d9Wrapper", "0"))
    for key, value in values.items():
        prefix, separator, remainder = key.partition(".")
        section, nested, name = remainder.partition(".")
        # An empty section would write a "[]" header that is dropped on re-read.
        if prefix != "dxwrapper" or not separator or not section or not name:
            continue
        if section == "Compatibility" and name in MANAGED_COMPATIBILITY_KEYS:
            continue
        sections[section].append((name, _ini_value(value)))
    lines = [
        "; per-game dxwrapper settings managed by WinSteam",
        "; https://github.com/elishacloud/dxwrapper",
    ]
    for section, entries in sections.items():
        lines.extend(("", f"[{section}]"))
        lines.extend(f"{name}={value}" for name, value in entries)
    return "\n".join(lines).rstrip() + "\n"


def selected_dxvk_dir(
    selection: DxvkSelection,
) -> Path:
    build = "dxvk-sarek" if selection.sarek else (
        "dxvk-low-latency" if selection.low_latency else "dxvk"
    )
    return Path(selection.tool_dir) / "files" / "lib" / "wine" / build


def ensure_d3d8_backend(
    selection: DxvkSelection,
    prefix: str | Path,
) -> tuple[Path, ...]:
    """Fill genuinely missing D3D8 and D3D9 prefix DLLs from one DXVK build."""
    source_root = selected_dxvk_dir(selection)
    installed: list[Path] = []
    layouts = (
        ("i386-windows", "syswow64"),
        ("x86_64-windows", "system32"),
    )
    for source_arch, destination_arch in layouts:
        for name in ("d3d8.dll", "d3d9.dll"):
            source = source_root / source_arch / name
            destination = (
                Path(prefix) / "drive_c" / "windows" / destination_arch / name
            )
            if destination.exists():
                # Existence is enough: Proton rewrites these copies at every session start.
                continue
            if not source.is_file():
                raise FileNotFoundError(source)
            atomic_write(destination, source.read_bytes())
            installed.append(destination)
    return tuple(installed)


def _file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _owned_files(target: Path) -> set[str]:
    try:
        data = json.loads((target / MARKER_NAME).read_text())
        files = data.get("files", {})
        if not isinstance(files, dict):
            return set()
        return {
            name for name, digest in files.items()
            if name in MANAGED_NAMES
            and (path := target / name).is_file()
            and _file_digest(path) == digest
        }
    except (OSError, ValueError, TypeError):
        return set()


def conflicting_files(target: str | Path, mode: str = "ddraw") -> tuple[Path, ...]:
    target = Path(target)
    stub = "d3d8.dll" if mode == "d3d8" else "ddraw.dll"
    required = {stub, "dxwrapper.dll", "dxwrapper.ini", "d3d9.dll"}
    owned = _owned_files(target)
    return tuple(
        target / name for name in sorted(required)
        if (target / name).exists() and name not in owned
    )


def prepare(
    target: str | Path,
    values: Mapping[str, str],
    mode: str = "ddraw",
    cache_root: str | Path | None = None,
) -> str:
    """Stage dxwrapper from cache_root (env.cache when None) for Proton's 32-bit DXVK backend."""
    target = Path(target)
    conflicts = conflicting_files(target, mode)
    if conflicts:
        names = ", ".join(path.name for path in conflicts)
        raise FileExistsError(
            f"dxwrapper cannot replace game-owned files: {names}"
        )
    runtime = install_runtime(cache_root)
    stub = "d3d8.dll" if mode == "d3d8" else "ddraw.dll"
    sources = {
        stub: runtime / stub,
        "dxwrapper.dll": runtime / "dxwrapper.dll",
    }
    missing = [path for path in sources.values() if not path.is_file()]
    if missing:
        raise FileNotFoundError(missing[0])
    target.mkdir(parents=True, exist_ok=True)
    # Steam's overlay does not hook an app-local d3d9.dll, so a copy WinSteam recorded is removed.
    wanted = set(sources) | {"dxwrapper.ini"}
    for name in _owned_files(target) - wanted:
        (target / name).unlink(missing_ok=True)
    files: dict[str, str] = {}
    for name, source in sources.items():
        destination = target / name
        atomic_write(destination, source.read_bytes())
        files[name] = _file_digest(destination)
    ini = target / "dxwrapper.ini"
    atomic_write(ini, render_ini(values, mode).encode())
    files[ini.name] = _file_digest(ini)
    marker = target / MARKER_NAME
    atomic_write(
        marker,
        (json.dumps({"version": VERSION, "files": files}, indent=2) + "\n").encode(),
    )
    return f"{stub.removesuffix('.dll')}=n,b;d3d9=n,b"


def cleanup(game_root: str | Path) -> tuple[Path, ...]:
    """Remove only unchanged files recorded by WinSteam's marker."""
    preserved: list[Path] = []
    for marker in Path(game_root).rglob(MARKER_NAME):
        try:
            files = json.loads(marker.read_text()).get("files", {})
        except (OSError, ValueError, TypeError):
            preserved.append(marker)
            continue
        if not isinstance(files, dict):
            preserved.append(marker)
            continue
        kept_here = False
        for name, digest in files.items():
            if not isinstance(name, str) or name not in MANAGED_NAMES:
                preserved.append(marker.parent / str(name))
                kept_here = True
                continue
            path = marker.parent / name
            if not path.exists():
                continue
            if _file_digest(path) == digest:
                path.unlink()
            else:
                preserved.append(path)
                kept_here = True
        # The marker stays while a file it names is still on disk, as the only record of its origin.
        if not kept_here:
            marker.unlink(missing_ok=True)
    return tuple(preserved)


def main(argv: list[str]) -> int:
    return runtime_command(
        argv, install_runtime, runtime_ready,
        "usage: python3 -m winsteam.renderer.dxwrapper [install|status]")


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
