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

On a native Steam install there is no sandbox and no extension point. Nothing
is downloaded there: the distribution package is the right answer and saying so
is more useful than installing a Flatpak that the games would never load.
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


def install(
    app: str = "com.valvesoftware.Steam",
    root: str | Path | None = None,
    run=None,
    flatpak: bool = True,
) -> tuple[bool, str]:
    """Put the layer where the sandboxed games load it from.

    Returns (installed, message). The message is what setup prints, so it says
    what to do next when nothing was installed rather than only that nothing
    was.
    """
    if not flatpak:
        return False, (
            "Steam is not a Flatpak here, so the layer extension would never "
            "be loaded. Install vkSumi from your distribution instead: the "
            "vksumi package on Arch, or the rpm or deb from the project's "
            "releases."
        )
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


def remove(app: str = "com.valvesoftware.Steam", run=None) -> tuple[bool, str]:
    version = steam_runtime_version(app, run)
    reference = f"{EXTENSION}//{version}" if version else EXTENSION
    result = _run(
        ["flatpak", "uninstall", "--user", "--noninteractive", reference], run
    )
    if result is None or result.returncode != 0:
        return False, "vkSumi was not removed"
    return True, "removed vkSumi"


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
        version = steam_runtime_version(app)
        ready = installed(version)
        print(f"{'ready' if ready else 'not installed'} (runtime {version or '?'})")
        return 0 if ready else 1
    if command == "remove":
        ok, message = remove(app)
        print(message)
        return 0 if ok else 1
    print("usage: winsteam_vksumi.py [install|status|remove]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
