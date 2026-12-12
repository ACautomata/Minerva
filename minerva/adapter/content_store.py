import os
import tempfile
from hashlib import sha256
from pathlib import Path


class FileContentStore:
    """Content-addressed source blobs on the shared cache filesystem.

    Bytes are keyed by their sha256 digest, so identical content submitted by
    unrelated requests occupies one file. Writes go to a temporary file in the
    destination directory and are renamed into place, which is atomic on POSIX:
    concurrent writers may race, but a reader never observes a partial blob.
    """

    def __init__(self, cache_dir: Path) -> None:
        self._root = cache_dir / "content" / "sha256"

    def find(self, digest: str) -> str | None:
        try:
            return self._path(digest).read_text(encoding="utf-8")
        except FileNotFoundError:
            return None

    def store(self, digest: str, content: str) -> None:
        path = self._path(digest)
        if path.exists():
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = content.encode("utf-8")
        if sha256(payload).hexdigest() != digest:
            raise ValueError(f"content does not match digest {digest}")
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

    def _path(self, digest: str) -> Path:
        if len(digest) != 64 or any(character not in "0123456789abcdef" for character in digest):
            raise ValueError(f"not a sha256 digest: {digest!r}")
        return self._root / digest[:2] / digest
