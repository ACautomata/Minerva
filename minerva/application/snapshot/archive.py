import base64
import binascii
import json
import zlib
from collections.abc import Mapping
from typing import Any

from minerva.application.environment.model import Limits
from minerva.application.snapshot.model import SnapshotError

ARCHIVE_ENCODING = "gzip+base64"
GZIP_WINDOW = zlib.MAX_WBITS | 16


class ArchiveDecoder:
    """Decode a ``gzip+base64`` snapshot archive into its manifest array.

    The decoded value is exactly the ``files`` array an inline submission would
    carry, so path validation, module derivation, roots handling and
    diagnostics are shared with inline snapshots rather than reimplemented.

    Every malformed archive - unknown encoding, wrong shape, bad base64, bad or
    truncated gzip, payload that is not a JSON array - is reported as
    ``archive_invalid``.
    """

    def decode(self, archive: Any, limits: Limits) -> list[Any]:
        compressed = self._compressed(archive)
        raw = self._inflate(compressed)
        return self._manifest(raw)

    def _compressed(self, archive: Any) -> bytes:
        if not isinstance(archive, Mapping):
            raise SnapshotError("archive_invalid", "archive must be an object")
        if archive.get("encoding") != ARCHIVE_ENCODING:
            raise SnapshotError(
                "archive_invalid",
                f"archive encoding must be {ARCHIVE_ENCODING!r}",
            )
        data = archive.get("data")
        if not isinstance(data, str):
            raise SnapshotError("archive_invalid", "archive data must be a base64 string")
        try:
            return base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError) as error:
            raise SnapshotError("archive_invalid", "archive data is not valid base64") from error

    def _inflate(self, compressed: bytes) -> bytes:
        inflater = zlib.decompressobj(GZIP_WINDOW)
        try:
            raw = inflater.decompress(compressed) + inflater.flush()
        except zlib.error as error:
            raise SnapshotError("archive_invalid", "archive data is not valid gzip") from error
        if not inflater.eof or inflater.unused_data:
            raise SnapshotError("archive_invalid", "archive is not a complete gzip stream")
        return raw

    def _manifest(self, raw: bytes) -> list[Any]:
        try:
            manifest = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise SnapshotError("archive_invalid", "archive payload is not valid JSON") from error
        if not isinstance(manifest, list):
            raise SnapshotError("archive_invalid", "archive payload must be a JSON array")
        return manifest
