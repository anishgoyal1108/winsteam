"""Replace a file in one step, with its bytes on the disk first.

Standard library only (os, tempfile, pathlib): a module that writes a file
this way does not load the downloader in winsteam.pinned_archive with it.
"""

import os
import tempfile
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
