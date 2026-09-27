"""Install vkSumi, the colour grading Vulkan layer, where the games can see it.

vkSumi is not bundled with Proton the way vkBasalt and the low latency layer
are, so nothing puts it on the loader's path by itself. Upstream publishes it
as a Flatpak layer extension built against one runtime version, which is the
form that matters here: the games run inside the Steam Flatpak, and an
extension named org.freedesktop.Platform.VulkanLayer.* is mounted under
/usr/lib/extensions/vulkan inside that sandbox automatically. That is exactly
how MangoHud and gamescope already reach the games on this machine, so there is
no override to grant and no layer path to set.

The branch has to match the runtime the Steam Flatpak actually runs on. A
25.08 bundle is not mounted into a 24.08 runtime, so the version is read from
the installed app rather than assumed, and each branch is pinned with its own
checksum.

On a native Steam install there is no sandbox and no extension point, so the
layer goes in by hand instead: the shared object is unpacked into WinSteam's
own data directory and a manifest naming it by absolute path is written to
$XDG_DATA_HOME/vulkan/implicit_layer.d, which the Vulkan loader reads without
any launch wiring. No root, and removing the two files undoes it.

That native build is 64-bit only, and so is every distribution package upstream
publishes. The Flatpak extension is the only place a 32-bit vkSumi exists, so a
32-bit game gets colour grading under Flatpak Steam and not under a native one.
That is upstream's packaging, not a choice made here.
"""

import hashlib
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path


EXTENSION = "org.freedesktop.Platform.VulkanLayer.vkSumi"
RELEASE = "v0.0.7"
BASE_URL = f"https://github.com/reakjra/vkSumi/releases/download/{RELEASE}/"

# One bundle per runtime branch, each pinned. A bundle is only ~90 KiB, so the
# cap is generous enough to survive a rebuild and still refuse a wrong file.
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

# The native install source. The Debian build is used rather than the Arch one
# because both need only GLIBC_2.33 while the Debian toolchain is the older of
# the two, so it is the one that runs on the widest range of hosts. It carries
# a single 64-bit layer; see the module docstring.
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
    """The runtime branch the Steam Flatpak runs on, or "" if not installed.

    Read from `flatpak info` rather than guessed, because installing a bundle
    for the wrong branch produces an extension that is never mounted and an
    enable switch that still does nothing.
    """
    result = _run(["flatpak", "info", app], run)
    if result is None or result.returncode != 0:
        return ""
    for line in (result.stdout or "").splitlines():
        name, separator, value = line.partition(":")
        if separator and name.strip().lower() == "runtime":
            # org.freedesktop.Platform/x86_64/25.08
            return value.strip().rsplit("/", 1)[-1]
    return ""


def installed(version: str = "", run=None) -> bool:
    """Whether the layer extension is already there for this runtime branch."""
    reference = f"{EXTENSION}//{version}" if version else EXTENSION
    result = _run(["flatpak", "info", reference], run)
    return bool(result and result.returncode == 0)


def cache_root(root: str | Path | None = None) -> Path:
    if root is not None:
        return Path(root)
    import os

    return Path(
        os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    ) / "winsteam"


def download_bundle(version: str, root: str | Path | None = None) -> Path:
    """Fetch one pinned bundle and verify it before it is ever installed."""
    try:
        name, digest = BUNDLES[version]
    except KeyError:
        raise ValueError(
            f"no vkSumi bundle is published for the {version} runtime"
        ) from None
    url = BASE_URL + name
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname != "github.com":
        raise ValueError("vkSumi bundle must come from GitHub over HTTPS")
    request = urllib.request.Request(
        url, headers={"User-Agent": "WinSteam vkSumi installer"}
    )
    with urllib.request.urlopen(request, timeout=120) as response:  # nosec B310
        payload = response.read(MAX_BUNDLE_SIZE + 1)
    if len(payload) > MAX_BUNDLE_SIZE:
        raise ValueError("vkSumi bundle exceeds the 8 MiB size limit")
    actual = hashlib.sha256(payload).hexdigest()
    if actual != digest:
        raise ValueError(f"vkSumi bundle checksum mismatch: {actual}")
    target = cache_root(root) / name
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".part")
    temporary.write_bytes(payload)
    temporary.replace(target)
    return target


def _data_home() -> Path:
    import os

    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")


def native_library_path(root: str | Path | None = None) -> Path:
    base = Path(root) if root is not None else _data_home()
    return base / "winsteam" / "vulkan" / "libVkLayer_vksumi.so"


def native_manifest_path(root: str | Path | None = None) -> Path:
    """Named for WinSteam so a distribution package's own file is untouched."""
    base = Path(root) if root is not None else _data_home()
    return base / "vulkan" / "implicit_layer.d" / "winsteam-vksumi.json"


def _fetch(name: str, digest: str) -> bytes:
    url = BASE_URL + name
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname != "github.com":
        raise ValueError("vkSumi downloads must come from GitHub over HTTPS")
    request = urllib.request.Request(
        url, headers={"User-Agent": "WinSteam vkSumi installer"}
    )
    with urllib.request.urlopen(request, timeout=120) as response:  # nosec B310
        payload = response.read(MAX_BUNDLE_SIZE + 1)
    if len(payload) > MAX_BUNDLE_SIZE:
        raise ValueError(f"{name} exceeds the 8 MiB size limit")
    actual = hashlib.sha256(payload).hexdigest()
    if actual != digest:
        raise ValueError(f"{name} checksum mismatch: {actual}")
    return payload


def extract_layer(package: bytes) -> bytes:
    """Pull the shared object out of a .deb without unpacking the rest.

    A .deb is an ar archive of three members. Only data.tar.* is wanted, and
    parsing the twenty bytes of header that lead to it avoids depending on
    dpkg, ar or a distribution's own tooling being present.
    """
    import tarfile
    from io import BytesIO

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
    """The manifest, with the library named absolutely.

    The loader resolves a bare name through the linker's search path, which
    would not find a layer that lives in WinSteam's own directory.
    """
    import json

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


def install_native(root: str | Path | None = None) -> tuple[bool, str]:
    library = native_library_path(root)
    manifest = native_manifest_path(root)
    if library.is_file() and manifest.is_file():
        return True, "already installed for a native Steam"
    payload = extract_layer(_fetch(NATIVE_PACKAGE, NATIVE_SHA256))
    library.parent.mkdir(parents=True, exist_ok=True)
    manifest.parent.mkdir(parents=True, exist_ok=True)
    temporary = library.with_suffix(".part")
    temporary.write_bytes(payload)
    temporary.replace(library)
    manifest.write_text(layer_manifest(library))
    return True, (
        f"installed vkSumi {RELEASE} for a native Steam "
        f"({manifest}); 64-bit games only, which is all upstream ships "
        "outside the Flatpak bundle"
    )


def remove_native(root: str | Path | None = None) -> bool:
    removed = False
    for path in (native_manifest_path(root), native_library_path(root)):
        try:
            path.unlink()
            removed = True
        except OSError:
            continue
    return removed


def install(
    app: str = "com.valvesoftware.Steam",
    root: str | Path | None = None,
    run=None,
    flatpak: bool = True,
) -> tuple[bool, str]:
    """Put the layer where this machine's games will load it from.

    Two mechanisms for the same result. Under Flatpak Steam the layer goes in
    as a VulkanLayer extension, which the sandbox mounts by itself; on a native
    Steam it is unpacked into a directory the loader already reads. Neither
    needs root and neither needs anything set at launch.

    root overrides wherever this writes: the download cache for the Flatpak
    bundle, the data directory for the native install. Returns (installed,
    message), and the message is what setup prints.
    """
    if not flatpak:
        # No sandbox and no extension point, so the layer is unpacked into a
        # directory the loader already reads. Nothing here needs root.
        return install_native(root)
    version = steam_runtime_version(app, run)
    if not version:
        return False, (
            f"could not read the runtime version of {app}, so the matching "
            "vkSumi bundle is unknown"
        )
    if installed(version, run):
        return True, f"already installed for the {version} runtime"
    if version not in BUNDLES:
        return False, (
            f"the Steam Flatpak runs on the {version} runtime and vkSumi "
            f"{RELEASE} only publishes bundles for "
            f"{', '.join(sorted(BUNDLES))}"
        )
    bundle = download_bundle(version, root)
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
    run=None,
    root: str | Path | None = None,
) -> tuple[bool, str]:
    """Undo either install. Both are tried, because which one ran is not
    something the caller should have to remember."""
    removed = remove_native(root)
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
    try:
        from winsteam_env import env

        app, is_flatpak = env.flatpak_app, env.flatpak
    except Exception:
        app, is_flatpak = "com.valvesoftware.Steam", True
    if command == "install":
        ok, message = install(app, flatpak=is_flatpak)
        print(message)
        return 0 if ok else 1
    if command == "status":
        if is_flatpak:
            version = steam_runtime_version(app)
            ready = installed(version)
            where = f"runtime {version or '?'}"
        else:
            ready = (
                native_library_path().is_file()
                and native_manifest_path().is_file()
            )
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
