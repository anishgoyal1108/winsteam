"""Download, verify and unpack pinned release archives.

Shared by the dxwrapper and Vulkan runtime installers so the transport
checks, the durability guarantee and their install|status command line are
written once.
"""

from collections.abc import Callable, Mapping
import hashlib
from dataclasses import dataclass, replace
import sys
import urllib.parse
import urllib.request
import zipfile
from io import BytesIO
from pathlib import Path

from winsteam.atomicfile import atomic_write


@dataclass(frozen=True)
class PinnedSource:
    """A pinned download: where it is, how big it may be, and its checksum."""

    url: str
    host: str
    sha256: str
    max_size: int
    label: str
    user_agent: str


def fetch_pinned(source: PinnedSource) -> bytes:
    """Fetch a pinned file over HTTPS and verify its size and checksum."""
    parsed_url = urllib.parse.urlsplit(source.url)
    if parsed_url.scheme != "https" or parsed_url.hostname != source.host:
        raise ValueError(f"{source.label} must use {source.host} over HTTPS")
    request = urllib.request.Request(
        source.url, headers={"User-Agent": source.user_agent})
    with urllib.request.urlopen(request, timeout=120) as response:  # nosec B310
        payload = response.read(source.max_size + 1)
    if len(payload) > source.max_size:
        raise ValueError(
            f"{source.label} exceeds the {source.max_size >> 20} MiB size limit"
        )
    digest = hashlib.sha256(payload).hexdigest()
    if digest != source.sha256:
        raise ValueError(f"{source.label} checksum mismatch: {digest}")
    return payload


def install_pinned_archive(
    source: PinnedSource,
    members: Mapping[str, str],
    base: Path,
) -> Path:
    """Fetch a pinned zip over HTTPS, verify its checksum, unpack members."""
    archive = fetch_pinned(replace(source, label=f"{source.label} archive"))
    with zipfile.ZipFile(BytesIO(archive)) as bundle:
        for member, destination in members.items():
            try:
                payload = bundle.read(member)
            except KeyError as error:
                # Every other thing wrong with an archive is a ValueError; a
                # valid zip that is not this one should not be the exception.
                raise ValueError(
                    f"{source.label} archive has no {member}") from error
            atomic_write(base / destination, payload)
    return base


def archive_unpacked(members: Mapping[str, str], base: Path) -> bool:
    """Whether every member of an archive is already a file at its place
    under base (members maps the archive's names to those places)."""
    return all((base / name).is_file() for name in members.values())


def ensure_pinned_archive(
    source: PinnedSource,
    members: Mapping[str, str],
    base: Path,
) -> Path:
    """base, once the archive is unpacked there; fetched only when a member
    is missing."""
    if archive_unpacked(members, base):
        return base
    return install_pinned_archive(source, members, base)


def runtime_command(
    argv: list[str],
    install: Callable[[], Path],
    ready: Callable[[], bool],
    usage: str,
) -> int:
    """The install|status command line of a pinned runtime module."""
    command = argv[1] if len(argv) > 1 else "status"
    if command == "install":
        print(install())
        return 0
    if command == "status":
        installed = ready()
        print("ready" if installed else "not installed")
        return 0 if installed else 1
    print(usage, file=sys.stderr)
    return 2
