"""What the Flatpak sandbox assigns and clears in the environment a game is started with."""

import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path


APP = "com.valvesoftware.Steam"


@dataclass(frozen=True)
class SandboxEnvironment:
    """The sandbox's last word on a variable, and where it came from."""

    assigned: dict[str, str] = field(default_factory=dict)
    cleared: frozenset[str] = frozenset()
    origin: dict[str, str] = field(default_factory=dict)
    # The file that had the last word, for a message; empty for the manifest.
    origin_path: dict[str, str] = field(default_factory=dict)
    app: str = APP

    def decides(self, name: str) -> bool:
        return name in self.assigned or name in self.cleared

    def __bool__(self) -> bool:
        return bool(self.assigned or self.cleared)


def _parse_sections(text: str) -> dict[str, list[str]]:
    """Flatpak's override files are key files: [Section] then key=value lines."""
    sections: dict[str, list[str]] = {}
    current = ""
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1]
            sections.setdefault(current, [])
            continue
        sections.setdefault(current, []).append(line)
    return sections


def parse_layer(text: str) -> tuple[dict[str, str], set[str]]:
    """One file's contribution: what it assigns and what it removes (an empty value removes)."""
    sections = _parse_sections(text)
    assigned: dict[str, str] = {}
    cleared: set[str] = set()
    for line in sections.get("Environment", []):
        name, separator, value = line.partition("=")
        name = name.strip()
        if not separator or not name:
            continue
        if value.strip():
            assigned[name] = value.strip()
            cleared.discard(name)
        else:
            cleared.add(name)
            assigned.pop(name, None)
    for line in sections.get("Context", []):
        key, separator, value = line.partition("=")
        if separator and key.strip() == "unset-environment":
            for name in value.split(";"):
                if name.strip():
                    cleared.add(name.strip())
                    assigned.pop(name.strip(), None)
    return assigned, cleared


def override_paths(app: str = APP, *, home: Path | None = None,
                   system: Path | None = None) -> list[tuple[str, Path]]:
    """The override files flatpak reads, in the order it applies them: the last mention wins."""
    environ = os.environ
    if system is None:
        system = Path(environ.get("FLATPAK_SYSTEM_DIR") or "/var/lib/flatpak")
    if home is not None:
        user = home / ".local/share/flatpak"
    elif environ.get("FLATPAK_USER_DIR"):
        user = Path(environ["FLATPAK_USER_DIR"])
    else:
        user = Path(environ.get("XDG_DATA_HOME")
                    or Path.home() / ".local/share") / "flatpak"
    return [
        ("the system-wide override for every app", system / "overrides/global"),
        (f"the system-wide override for {app}", system / "overrides" / app),
        ("your override for every app", user / "overrides/global"),
        (f"your override for {app}", user / "overrides" / app),
    ]


def sandbox_environment(
    app: str = APP,
    *,
    metadata: str = "",
    home: Path | None = None,
    system: Path | None = None,
) -> SandboxEnvironment:
    """Combine the app's own metadata with every override file that exists."""
    assigned: dict[str, str] = {}
    cleared: set[str] = set()
    origin: dict[str, str] = {}

    layers = [("the Steam Flatpak's own manifest", "", metadata)]
    for label, path in override_paths(app, home=home, system=system):
        try:
            layers.append((label, str(path), path.read_text(errors="replace")))
        except OSError:
            continue

    origin_path: dict[str, str] = {}
    for label, path_text, text in layers:
        if not text:
            continue
        layer_assigned, layer_cleared = parse_layer(text)
        for name, value in layer_assigned.items():
            assigned[name] = value
            cleared.discard(name)
            origin[name] = label
            origin_path[name] = path_text
        for name in layer_cleared:
            cleared.add(name)
            assigned.pop(name, None)
            origin[name] = label
            origin_path[name] = path_text
    return SandboxEnvironment(
        assigned, frozenset(cleared), origin, origin_path, app
    )


def read_metadata(app: str = APP, run=None) -> str:
    """The app manifest's [Environment], which also beats the host value."""
    run = run or subprocess.run
    try:
        result = run(
            ["flatpak", "info", "--show-metadata", app],
            capture_output=True, text=True, timeout=10, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout if result.returncode == 0 else ""
