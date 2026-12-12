import base64
import json
import zlib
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
    """

    def decode(self, archive: Any, limits: Limits) -> list[Any]:
        compressed = self._compressed(archive)
        raw = self._inflate(compressed)
        return self._manifest(raw)

    def _compressed(self, archive: Any) -> bytes:
        data = archive["data"]
        return base64.b64decode(data)

    def _inflate(self, compressed: bytes) -> bytes:
        inflater = zlib.decompressobj(GZIP_WINDOW)
        return inflater.decompress(compressed) + inflater.flush()

    def _manifest(self, raw: bytes) -> list[Any]:
        return json.loads(raw.decode("utf-8"))
