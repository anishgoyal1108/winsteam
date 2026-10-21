"""Download, verify and unpack pinned release archives.

Shared by the dxwrapper and Vulkan runtime installers so the transport
checks and the durability guarantee are written once.
"""

import hashlib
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


def fetch_pinned(
    url: str,
    host: str,
    sha256: str,
    max_size: int,
    label: str,
    user_agent: str,
) -> bytes:
    """Fetch a pinned file over HTTPS and verify its size and checksum."""
    parsed_url = urllib.parse.urlsplit(url)
    if parsed_url.scheme != "https" or parsed_url.hostname != host:
        raise ValueError(f"{label} must use {host} over HTTPS")
    request = urllib.request.Request(url, headers={"User-Agent": user_agent})
    with urllib.request.urlopen(request, timeout=120) as response:  # nosec B310
        payload = response.read(max_size + 1)
    if len(payload) > max_size:
        raise ValueError(
            f"{label} exceeds the {max_size >> 20} MiB size limit"
        )
    digest = hashlib.sha256(payload).hexdigest()
    if digest != sha256:
        raise ValueError(f"{label} checksum mismatch: {digest}")
    return payload


def install_pinned_archive(
    url: str,
    host: str,
    sha256: str,
    max_size: int,
    members: dict[str, str],
    base: Path,
    label: str,
    user_agent: str,
) -> Path:
    """Fetch a pinned zip over HTTPS, verify its checksum, unpack members."""
    archive = fetch_pinned(
        url, host, sha256, max_size, f"{label} archive", user_agent
    )
    with zipfile.ZipFile(BytesIO(archive)) as bundle:
        for member, destination in members.items():
            try:
                payload = bundle.read(member)
            except KeyError as error:
                # Every other thing wrong with an archive is a ValueError; a
                # valid zip that is not this one should not be the exception.
                raise ValueError(f"{label} archive has no {member}") from error
            atomic_write(base / destination, payload)
    return base
