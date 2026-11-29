#!/usr/bin/env python3
"""Install vkSumi, the colour grading Vulkan layer, where the games can see it."""

import json
import os
import subprocess
import sys
import tarfile
from io import BytesIO
from pathlib import Path

from winsteam.env import env
from winsteam.atomicfile import atomic_write
from winsteam.pinned_archive import PinnedSource, fetch_pinned


EXTENSION = "org.freedesktop.Platform.VulkanLayer.vkSumi"
RELEASE = "v0.0.7"
BASE_URL = f"https://github.com/reakjra/vkSumi/releases/download/{RELEASE}/"

# One pinned bundle per runtime branch; the size cap refuses a wrong file.
BUNDLES = {
    "24.08": (
        "vkSumi-24.08.flatpak",
        "7bc40bef447ccfb0c57ff2fbc0556a2d419e2e2065f0e17e028b5a41ba375f5e",
    ),
    "25.08": (
        "vkSumi-25.08.flatpak",
        "e2e0e80dc6ca1bf7bd39ce85030b5c573e1999eb500c9960f3e6e465fd06b57f",
    ),
}
MAX_BUNDLE_SIZE = 8 * 1024 * 1024

# The native install source: the Debian build runs on the widest range of hosts, 64-bit only.
NATIVE_PACKAGE = "vksumi_0.0.7_amd64.deb"
NATIVE_SHA256 = "e162a37c3dabc14d811bb9e1b2a79728d6ce43262c0eb90ff9b5dcb5d0210ab1"
NATIVE_MEMBER = "./usr/lib/x86_64-linux-gnu/libVkLayer_vksumi.so"
LAYER_NAME = "VK_LAYER_vksumi_color_grading"


def _run(command, run=None):
    run = run or subprocess.run
    try:
        return run(command, capture_output=True, text=True, timeout=120,
                   check=False)
    except (OSError, subprocess.SubprocessError):
        return None


def steam_runtime_version(app: str = "com.valvesoftware.Steam", run=None) -> str:
    """The runtime branch the Steam Flatpak runs on, or "" if not installed."""
    result = _run(["flatpak", "info", app], run)
    if result is None or result.returncode != 0:
        return ""
    for line in (result.stdout or "").splitlines():
        name, separator, value = line.partition(":")
        if separator and name.strip().lower() == "runtime":
            # org.freedesktop.Platform/x86_64/25.08
            return value.strip().rsplit("/", 1)[-1]
    return ""


def installed_flatpak(version: str = "", run=None) -> bool:
    """Whether the layer extension is already there for this runtime branch."""
    reference = f"{EXTENSION}//{version}" if version else EXTENSION
    result = _run(["flatpak", "info", reference], run)
    return bool(result and result.returncode == 0)


def cache_root(root: str | Path | None = None) -> Path:
    return Path(root) if root is not None else env.cache


def download_bundle(version: str, root: str | Path | None = None) -> Path:
    """Fetch one pinned bundle and verify it before it is ever installed."""
    try:
        name, digest = BUNDLES[version]
    except KeyError:
        raise ValueError(
            f"no vkSumi bundle is published for the {version} runtime"
        ) from None
    payload = _fetch(name, digest)
    target = cache_root(root) / name
    atomic_write(target, payload)
    return target


def _data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")


def native_library_path(root: str | Path | None = None) -> Path:
    base = Path(root) if root is not None else _data_home()
    return base / "winsteam" / "vulkan" / "libVkLayer_vksumi.so"


def native_manifest_path(root: str | Path | None = None) -> Path:
    """Named for WinSteam so a distribution package's own file is untouched."""
    base = Path(root) if root is not None else _data_home()
    return base / "vulkan" / "implicit_layer.d" / "winsteam-vksumi.json"


def _fetch(name: str, digest: str) -> bytes:
    return fetch_pinned(PinnedSource(
        BASE_URL + name,
        "github.com",
        digest,
        MAX_BUNDLE_SIZE,
        name,
        "WinSteam vkSumi installer",
    ))


def extract_layer(package: bytes) -> bytes:
    """Pull the shared object out of a .deb (an ar archive) without dpkg or ar."""
    if not package.startswith(b"!<arch>\n"):
        raise ValueError("vkSumi package is not an ar archive")
    offset = 8
    while offset + 60 <= len(package):
        header = package[offset:offset + 60]
        name = header[0:16].decode("ascii", "replace").strip().rstrip("/")
        try:
            size = int(header[48:58].decode("ascii", "replace").strip())
        except ValueError:
            raise ValueError("vkSumi package has a malformed ar header") from None
        body = package[offset + 60:offset + 60 + size]
        if name.startswith("data.tar"):
            with tarfile.open(fileobj=BytesIO(body)) as archive:
                try:
                    member = archive.extractfile(NATIVE_MEMBER)
                except KeyError:
                    member = None
                if member is None:
                    raise ValueError(
                        f"vkSumi package does not contain {NATIVE_MEMBER}"
                    )
                return member.read()
        # ar pads every member to an even offset.
        offset += 60 + size + (size % 2)
    raise ValueError("vkSumi package has no data member")


def layer_manifest(library: Path) -> str:
    """The manifest, with the library named absolutely so the loader finds it outside its path."""
    return json.dumps({
        "file_format_version": "1.0.0",
        "layer": {
            "name": LAYER_NAME,
            "type": "GLOBAL",
            "library_path": str(library),
            "api_version": "1.4.0",
            "implementation_version": "1",
            "description": "vkSumi runtime color grading",
            "functions": {
                "vkGetInstanceProcAddr": "vksumi_GetInstanceProcAddr",
                "vkGetDeviceProcAddr": "vksumi_GetDeviceProcAddr",
            },
            "enable_environment": {"ENABLE_VKSUMI": "1"},
            "disable_environment": {"DISABLE_VKSUMI": "1"},
        },
    }, indent=4) + "\n"


def installed_native(root: str | Path | None = None) -> bool:
    return (native_library_path(root).is_file()
            and native_manifest_path(root).is_file())


def install_native(root: str | Path | None = None) -> tuple[bool, str]:
    library = native_library_path(root)
    manifest = native_manifest_path(root)
    if installed_native(root):
        return True, "already installed for a native Steam"
    try:
        payload = extract_layer(_fetch(NATIVE_PACKAGE, NATIVE_SHA256))
    except (ValueError, OSError) as error:
        return False, f"could not fetch vkSumi: {error}"
    try:
        atomic_write(library, payload)
        atomic_write(manifest, layer_manifest(library).encode())
    except OSError as error:
        return False, f"could not install vkSumi: {error}"
    return True, (
        f"installed vkSumi {RELEASE} for a native Steam "
        f"({manifest}); 64-bit games only, which is all upstream ships "
        "outside the Flatpak bundle"
    )


def remove_native(root: str | Path | None = None) -> tuple[bool, str]:
    removed = False
    for path in (native_manifest_path(root), native_library_path(root)):
        try:
            path.unlink()
            removed = True
        except OSError:
            continue
    if removed:
        return True, "removed the native vkSumi layer"
    return False, "vkSumi was not installed natively"


def install(
    app: str = "com.valvesoftware.Steam",
    root: str | Path | None = None,
    run=None,
    flatpak: bool = True,
) -> tuple[bool, str]:
    """Install the layer as a Flatpak extension, or natively; returns (installed, message)."""
    if not flatpak:
        # No sandbox and no extension point, so the layer goes where the loader already reads.
        return install_native(root)
    version = steam_runtime_version(app, run)
    if not version:
        return False, (
            f"could not read the runtime version of {app}, so the matching "
            "vkSumi bundle is unknown"
        )
    if installed_flatpak(version, run):
        return True, f"already installed for the {version} runtime"
    if version not in BUNDLES:
        return False, (
            f"the Steam Flatpak runs on the {version} runtime and vkSumi "
            f"{RELEASE} only publishes bundles for "
            f"{', '.join(sorted(BUNDLES))}"
        )
    try:
        bundle = download_bundle(version, root)
    except (ValueError, OSError) as error:
        return False, f"could not fetch vkSumi: {error}"
    result = _run(
        ["flatpak", "install", "--user", "--noninteractive", "--bundle",
         str(bundle)],
        run,
    )
    if result is None or result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip() if result else ""
        return False, f"flatpak refused the vkSumi bundle: {detail}"
    return True, f"installed vkSumi {RELEASE} for the {version} runtime"


def remove(
    app: str = "com.valvesoftware.Steam",
    root: str | Path | None = None,
    run=None,
) -> tuple[bool, str]:
    """Undo either install; both are tried, so the caller need not know which one ran."""
    removed, _detail = remove_native(root)
    version = steam_runtime_version(app, run)
    reference = f"{EXTENSION}//{version}" if version else EXTENSION
    result = _run(
        ["flatpak", "uninstall", "--user", "--noninteractive", reference], run
    )
    if result is not None and result.returncode == 0:
        removed = True
    return (removed, "removed vkSumi" if removed else "vkSumi was not installed")


def main(argv: list[str]) -> int:
    command = argv[1] if len(argv) > 1 else "status"
    app, is_flatpak = env.flatpak_app, env.flatpak
    if command == "install":
        ok, message = install(app, flatpak=is_flatpak)
        print(message)
        return 0 if ok else 1
    if command == "status":
        if is_flatpak:
            version = steam_runtime_version(app)
            ready = installed_flatpak(version)
            where = f"runtime {version or '?'}"
        else:
            ready = installed_native()
            where = "native"
        print(f"{'ready' if ready else 'not installed'} ({where})")
        return 0 if ready else 1
    if command == "remove":
        ok, message = remove(app)
        print(message)
        return 0 if ok else 1
    print("usage: winsteam_vksumi.py [install|status|remove]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
