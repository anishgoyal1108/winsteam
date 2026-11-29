"""Find which implicit Vulkan layers a game's loader can load."""

from collections.abc import Iterable
from pathlib import Path

from winsteam.env import env

# System implicit-layer directories; the manifests sit directly inside.
LAYER_DIRS = (
    Path("/usr/share/vulkan/implicit_layer.d"),
    Path("/usr/local/share/vulkan/implicit_layer.d"),
    Path("/etc/vulkan/implicit_layer.d"),
    Path.home() / ".local/share/vulkan/implicit_layer.d",
)

# Flatpak runtimes are globbed at the fixed manifest depth: a full rglob takes seconds.
FLATPAK_RUNTIME_ROOTS = (
    Path("/var/lib/flatpak/runtime"),
    Path.home() / ".local/share/flatpak/runtime",
)
_FLATPAK_LAYER_GLOBS = (
    "*/*/*/active/files/share/vulkan/implicit_layer.d",
    "*/*/*/active/files/vulkan/implicit_layer.d",
)


def _tool_layer_roots():
    """Layer roots of the selected Proton build, which Proton adds to the loader path itself."""
    if env.tool_dir is None:
        return ()
    return (Path(env.tool_dir) / "files/share",)


def _implicit_layer_dirs():
    """Yield every implicit-layer directory the loader would consult."""
    yield from LAYER_DIRS
    for root in FLATPAK_RUNTIME_ROOTS:
        for pattern in _FLATPAK_LAYER_GLOBS:
            try:
                yield from root.glob(pattern)
            except OSError:
                continue
    for root in _tool_layer_roots():
        # The build's layers sit one level down, in per-layer directories or a plain vulkan/ one.
        for pattern in ("*/implicit_layer.d", "vulkan/implicit_layer.d"):
            try:
                yield from root.glob(pattern)
            except OSError:
                continue


def installed_layers(enable_variables: Iterable[str]) -> set[str]:
    """Return the subset of `enable_variables` that some layer manifest declares."""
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
    """Whether the implicit Vulkan layer switched on by this variable is present."""
    return enable_variable in installed_layers((enable_variable,))
