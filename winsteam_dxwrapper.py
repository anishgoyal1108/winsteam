#!/usr/bin/env python3
"""Install and stage dxwrapper without overwriting game-owned files."""

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import sys
import tempfile
import urllib.parse
import urllib.request
import zipfile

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
# The conversion switches this module owns. They are decided by the mode, not
# by a stored setting, so they are dropped on the way in and on the way out;
# one list for both directions, because a setting that renders but does not
# parse silently turns the conversion off in the mode that requires it.
MANAGED_COMPATIBILITY_KEYS = frozenset({
    "Dd7to9", "D3d8to9", "EnableD3d9Wrapper",
})
MANAGED_NAMES = frozenset({
    "ddraw.dll", "d3d8.dll", "d3d9.dll", "dxwrapper.dll", "dxwrapper.ini",
})
FALSE_VALUES = frozenset({"0", "false", "no", "off"})
TRUE_VALUES = frozenset({"1", "true", "yes", "on"})


@dataclass(frozen=True)
class IniIssue:
    category: str
    key: str
    reason: str


@dataclass(frozen=True)
class DxvkSelection:
    """One DXVK build used consistently across a renderer chain."""

    tool_dir: str | Path
    sarek: bool = False
    low_latency: bool = False
    cache_root: str | Path | None = None


def _atomic_write(path: Path, data: bytes) -> None:
    """Replace a file in one step, with the bytes already on the disk.

    Without the flush and fsync, a power loss between the rename and the
    writeback leaves a zero-length DLL that runtime_ready() counts as
    installed. NamedTemporaryFile also creates 0600, which would leave a
    staged DLL readable only by the user who downloaded it.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent,
            prefix=f".{path.name}.",
            delete=False,
        ) as output:
            temporary = Path(output.name)
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def runtime_root(root: str | Path | None = None) -> Path:
    if root is not None:
        base = Path(root)
    else:
        base = Path(
            os.environ.get("WINSTEAM_CACHE")
            or Path.home() / ".cache" / "winsteam"
        )
    return base / "dxwrapper" / VERSION


def runtime_ready(root: str | Path | None = None) -> bool:
    base = runtime_root(root)
    return all((base / name).is_file() for name in ARCHIVE_MEMBERS.values())


def install_runtime(root: str | Path | None = None) -> Path:
    """Download one pinned dxwrapper release and verify it before extraction."""
    base = runtime_root(root)
    if runtime_ready(root):
        return base
    parsed_url = urllib.parse.urlsplit(ARCHIVE_URL)
    if parsed_url.scheme != "https" or parsed_url.hostname != "github.com":
        raise ValueError("dxwrapper archive must use GitHub over HTTPS")
    request = urllib.request.Request(
        ARCHIVE_URL,
        headers={"User-Agent": "WinSteam dxwrapper installer"},
    )
    with urllib.request.urlopen(request, timeout=120) as response:  # nosec B310
        archive = response.read(MAX_ARCHIVE_SIZE + 1)
    if len(archive) > MAX_ARCHIVE_SIZE:
        raise ValueError("dxwrapper archive exceeds the 64 MiB size limit")
    digest = hashlib.sha256(archive).hexdigest()
    if digest != ARCHIVE_SHA256:
        raise ValueError(
            f"dxwrapper archive checksum mismatch: {digest}"
        )
    with zipfile.ZipFile(BytesIO(archive)) as bundle:
        for member, destination in ARCHIVE_MEMBERS.items():
            try:
                payload = bundle.read(member)
            except KeyError as error:
                # Every other thing wrong with an archive is a ValueError; a
                # valid zip that is not this one should not be the exception.
                raise ValueError(
                    f"dxwrapper archive has no {member}") from error
            _atomic_write(base / destination, payload)
    return base


def _config_key(section: str, name: str) -> str:
    return f"dxwrapper.{section}.{name}"


def parse_ini(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    section = ""
    for line in (text or "").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith((";", "#")):
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1].strip()
            continue
        name, separator, value = line.partition("=")
        if separator and section:
            name = name.strip()
            if section == "Compatibility" and name in MANAGED_COMPATIBILITY_KEYS:
                continue
            values[_config_key(section, name)] = value.strip()
    return values


def parse_ini_issues(text: str) -> list[IniIssue]:
    seen: dict[str, tuple[str, int]] = {}
    issues: list[IniIssue] = []
    section = ""
    for line_number, line in enumerate((text or "").splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith((";", "#")):
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1].strip()
            continue
        name, separator, value = line.partition("=")
        if not separator or not section:
            issues.append(IniIssue(
                "Unrecognized dxwrapper line",
                f"line {line_number}",
                f"Line {line_number} is not inside an INI section with a key=value setting.",
            ))
            continue
        key = _config_key(section, name.strip())
        if key in seen:
            previous_value, previous_line = seen[key]
            issues.append(IniIssue(
                "Repeated dxwrapper setting",
                key,
                f"{key} is set on lines {previous_line} and {line_number} with values {previous_value!r} and {value.strip()!r}.",
            ))
        seen[key] = (value.strip(), line_number)
    return issues


def _ini_value(value: str) -> str:
    """One INI value, normalised. Raises ValueError for one that cannot be
    written as a single setting.

    The file has no escaping, so a value carrying a line break comes back as
    two settings and one starting with "[" comes back as a section header:
    either lets a stored value write dxwrapper configuration of its own.
    """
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
        # Older dxwrapper releases implicitly enable their D3D9 API hook when
        # options such as FullscreenWindowMode are active. That hook replaces
        # Direct3DCreate9 before Steam can wrap it, so the overlay never sees
        # the translated device. The converter still calls D3D9 without it.
        sections["Compatibility"].append(("EnableD3d9Wrapper", "0"))
    for key, value in values.items():
        prefix, separator, remainder = key.partition(".")
        section, nested, name = remainder.partition(".")
        # The section itself has to be there: testing only the separator let a
        # key with an empty section write a "[]" header, which is then dropped
        # on re-read and leaves a bogus section behind.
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
                continue
            if not source.is_file():
                raise FileNotFoundError(source)
            _atomic_write(destination, source.read_bytes())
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
    selection: DxvkSelection,
    mode: str = "ddraw",
) -> str:
    """Stage dxwrapper and use Proton's selected 32-bit DXVK backend."""
    target = Path(target)
    conflicts = conflicting_files(target, mode)
    if conflicts:
        names = ", ".join(path.name for path in conflicts)
        raise FileExistsError(
            f"dxwrapper cannot replace game-owned files: {names}"
        )
    runtime = install_runtime(selection.cache_root)
    stub = "d3d8.dll" if mode == "d3d8" else "ddraw.dll"
    sources = {
        stub: runtime / stub,
        "dxwrapper.dll": runtime / "dxwrapper.dll",
    }
    missing = [path for path in sources.values() if not path.is_file()]
    if missing:
        raise FileNotFoundError(missing[0])
    target.mkdir(parents=True, exist_ok=True)
    # App-local d3d9.dll files are not hooked by Steam's D3D9 overlay. Remove
    # only a copy recorded by an older WinSteam marker. A game-owned file was
    # rejected above and is never deleted here. Proton supplies the selected
    # standard, Sarek, or low-latency DXVK build through its system DLL path.
    wanted = set(sources) | {"dxwrapper.ini"}
    for name in _owned_files(target) - wanted:
        (target / name).unlink(missing_ok=True)
    files: dict[str, str] = {}
    for name, source in sources.items():
        destination = target / name
        _atomic_write(destination, source.read_bytes())
        files[name] = _file_digest(destination)
    ini = target / "dxwrapper.ini"
    _atomic_write(ini, render_ini(values, mode).encode())
    files[ini.name] = _file_digest(ini)
    marker = target / MARKER_NAME
    _atomic_write(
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
        # The marker is the only record that WinSteam put anything here. While
        # something it names is still on disk, removing it would leave those
        # files behind with nothing to say where they came from.
        if not kept_here:
            marker.unlink(missing_ok=True)
    return tuple(preserved)


def main(argv: list[str]) -> int:
    command = argv[1] if len(argv) > 1 else "status"
    if command == "install":
        print(install_runtime())
        return 0
    if command == "status":
        print("ready" if runtime_ready() else "not installed")
        return 0 if runtime_ready() else 1
    print("usage: winsteam_dxwrapper.py [install|status]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
