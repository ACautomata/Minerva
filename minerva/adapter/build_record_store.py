import json
import os
import tempfile
from pathlib import Path

from minerva.application.build.model import BuildRecord

SHA256_HEX_LENGTH = 64
HEX_DIGITS = frozenset("0123456789abcdef")


class FileBuildRecordStore:
    """Build records on the shared cache filesystem.

    Layout: ``<cache>/builds/<build_id[:2]>/<build_id>.json``. A record is
    written to a temporary name in the destination directory and renamed into
    place, which is atomic on POSIX, so a replica reading a record another
    replica is writing never observes a half-written file. The record is
    content-addressed by the derived build id, not by connection or process,
    which is what lets any replica answer ``get_build``.
    """

    def __init__(self, cache_dir: Path) -> None:
        self._root = cache_dir / "builds"

    def save(self, record: BuildRecord) -> None:
        path = self._path(record.build_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(record.to_dict(), ensure_ascii=False, sort_keys=True).encode("utf-8")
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

    def load(self, build_id: str) -> BuildRecord | None:
        try:
            path = self._path(build_id)
        except ValueError:
            # An id that cannot name a record is simply absent: the use case
            # reports the contractual ``build_not_found`` / ``not_found``
            # instead of a generic internal fault.
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return None
        if not isinstance(payload, dict):
            return None
        try:
            return BuildRecord.from_dict(payload)
        except (KeyError, TypeError, ValueError):
            return None

    def _path(self, build_id: str) -> Path:
        if len(build_id) != SHA256_HEX_LENGTH or any(
            character not in HEX_DIGITS for character in build_id
        ):
            raise ValueError(f"not a sha256 digest: {build_id!r}")
        return self._root / build_id[:2] / f"{build_id}.json"
