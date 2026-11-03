"""Download, verify and unpack pinned release archives.

Shared by the dxwrapper and Vulkan runtime installers so the transport
checks and the durability guarantee are written once.
"""

import hashlib
from dataclasses import dataclass, replace
import os
import tempfile
import urllib.parse
import urllib.request
import zipfile
from io import BytesIO
from pathlib import Path


def atomic_write(path: Path, data: bytes) -> None:
    """Replace a file in one step, with the bytes already on the disk.

    Without the flush and fsync, a power loss between the rename and the
    writeback leaves a zero-length file that a readiness check counts as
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
    members: dict[str, str],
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
