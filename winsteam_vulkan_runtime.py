#!/usr/bin/env python3
"""Provide verified Windows Khronos loaders for Steam's Vulkan overlay."""

import hashlib
from io import BytesIO
import os
from pathlib import Path
import sys
import tempfile
import urllib.parse
import urllib.request
import zipfile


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


def _atomic_write(path: Path, data: bytes) -> None:
    """Replace a file in one step, with the bytes already on the disk.

    Without the flush and fsync, a power loss between the rename and the
    writeback leaves a zero-length loader that runtime_ready() counts as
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


def copy_loader(source: Path, destination: Path) -> None:
    """Copy a loader without exposing a partially written game-side DLL."""
    _atomic_write(destination, source.read_bytes())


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
    parsed_url = urllib.parse.urlsplit(ARCHIVE_URL)
    if parsed_url.scheme != "https" or parsed_url.hostname != "sdk.lunarg.com":
        raise ValueError("Vulkan runtime archive must use LunarG over HTTPS")
    request = urllib.request.Request(
        ARCHIVE_URL,
        headers={"User-Agent": "WinSteam Vulkan overlay installer"},
    )
    with urllib.request.urlopen(request, timeout=120) as response:  # nosec B310
        archive = response.read(MAX_ARCHIVE_SIZE + 1)
    if len(archive) > MAX_ARCHIVE_SIZE:
        raise ValueError("Vulkan runtime archive exceeds the 32 MiB size limit")
    digest = hashlib.sha256(archive).hexdigest()
    if digest != ARCHIVE_SHA256:
        raise ValueError(f"Vulkan runtime archive checksum mismatch: {digest}")
    with zipfile.ZipFile(BytesIO(archive)) as bundle:
        for member, destination in ARCHIVE_MEMBERS.items():
            try:
                payload = bundle.read(member)
            except KeyError as error:
                # Every other thing wrong with an archive is a ValueError; a
                # valid zip that is not this one should not be the exception.
                raise ValueError(
                    f"Vulkan runtime archive has no {member}") from error
            _atomic_write(base / destination, payload)
    return base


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
    print("usage: winsteam_vulkan_runtime.py [install|status]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
