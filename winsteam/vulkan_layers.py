"""Which implicit Vulkan layers a game's loader would find on this machine."""

from collections.abc import Iterable
from pathlib import Path

from winsteam.env import env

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
