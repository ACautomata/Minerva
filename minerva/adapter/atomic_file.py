import os
import tempfile
from pathlib import Path


class AtomicFileWriter:
    """Put bytes at a path under one atomic POSIX rename.

    The payload is written to a temporary file in the destination directory --
    so the rename never crosses a filesystem -- flushed, fsynced, and renamed
    into place. Concurrent writers may race, but a reader observes either the
    old file or the complete new one, never a partial write.
    """

    def write(self, path: Path, payload: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
