"""Provide verified Windows Khronos loaders for Steam's Vulkan overlay."""

import os
from pathlib import Path
import sys

from winsteam.pinned_archive import PinnedSource, atomic_write, install_pinned_archive


VERSION = "1.3.296.0"
ARCHIVE_URL = (
    "https://sdk.lunarg.com/sdk/download/"
    f"{VERSION}/windows/vulkan-runtime-components.zip"
)
ARCHIVE_SHA256 = "e0429f91cf356fe99e381f7d22e568ac81945669f1be1772d933a0d189230452"
MAX_ARCHIVE_SIZE = 32 * 1024 * 1024
ARCHIVE_ROOT = f"VulkanRT-{VERSION}-Components"
# Archive member -> where it goes under the runtime root, the same way round
# as the dxwrapper installer's table. Written the other way round in one of
# the two modules, the pair read alike and meant opposite things.
ARCHIVE_MEMBERS = {
    f"{ARCHIVE_ROOT}/VulkanRT-License.txt": "VulkanRT-License.txt",
    f"{ARCHIVE_ROOT}/x86/vulkan-1.dll": "x86/vulkan-1.dll",
    f"{ARCHIVE_ROOT}/x64/vulkan-1.dll": "x64/vulkan-1.dll",
}


def copy_loader(source: Path, destination: Path) -> None:
    """Copy a loader without exposing a partially written game-side DLL."""
    atomic_write(destination, source.read_bytes())


def runtime_root(root: str | Path | None = None) -> Path:
    base = Path(root) if root is not None else Path(
        os.environ.get("WINSTEAM_CACHE")
        or Path.home() / ".cache" / "winsteam"
    )
    return base / "vulkan-runtime" / VERSION


def loader_path(bits: int, root: str | Path | None = None) -> Path:
    architecture = {32: "x86", 64: "x64"}.get(bits)
    if architecture is None:
        raise ValueError(f"unsupported executable bitness: {bits}")
    return runtime_root(root) / architecture / "vulkan-1.dll"


def runtime_ready(root: str | Path | None = None) -> bool:
    base = runtime_root(root)
    return all((base / name).is_file() for name in ARCHIVE_MEMBERS.values())


def install_runtime(root: str | Path | None = None) -> Path:
    """Download and verify the pinned LunarG runtime component archive."""
    base = runtime_root(root)
    if runtime_ready(root):
        return base
    source = PinnedSource(
        ARCHIVE_URL, "sdk.lunarg.com", ARCHIVE_SHA256, MAX_ARCHIVE_SIZE,
        "Vulkan runtime", "WinSteam Vulkan overlay installer",
    )
    return install_pinned_archive(source, ARCHIVE_MEMBERS, base)


def ensure_loader(bits: int, root: str | Path | None = None) -> Path:
    path = loader_path(bits, root)
    if not path.is_file():
        install_runtime(root)
    return path


def main(argv: list[str]) -> int:
    command = argv[1] if len(argv) > 1 else "status"
    if command == "install":
        print(install_runtime())
        return 0
    if command == "status":
        print("ready" if runtime_ready() else "not installed")
        return 0 if runtime_ready() else 1
    print("usage: python3 -m winsteam.vulkan_runtime [install|status]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
