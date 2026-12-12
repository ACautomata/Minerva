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
COMPRESSED_CHUNK_BYTES = 4096


class GzipBase64ArchiveReader:
    """Decode a ``gzip+base64`` snapshot archive into its manifest array.

    The decoded value is exactly the ``files`` array an inline submission would
    carry, so path validation, module derivation, roots handling and
    diagnostics are shared with inline snapshots rather than reimplemented.

    Every malformed archive - unknown encoding, wrong shape, bad base64, bad or
    truncated gzip, payload that is not a JSON array - is reported as
    ``archive_invalid``.

    Limits are enforced on the stream itself, never after the whole payload has
    been materialised. Inflation stops at ``max_source_bytes + 1`` bytes, so a
    decompression bomb is rejected before it can grow. Expansion beyond
    ``max_compression_ratio`` decompressed bytes per compressed byte is a size
    problem and is reported as ``input_too_large``, the same code as exceeding
    ``max_source_bytes``.
    """

    def __init__(self, limits: Limits) -> None:
        self._limits = limits

    def read(self, archive: object) -> list[object]:
        compressed = self._compressed(archive)
        raw = self._inflate(compressed)
        return self._manifest(raw)

    def _compressed(self, archive: object) -> bytes:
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
        raw = bytearray()
        consumed = 0
        try:
            for position in range(0, len(compressed), COMPRESSED_CHUNK_BYTES):
                chunk = compressed[position : position + COMPRESSED_CHUNK_BYTES]
                output = inflater.decompress(
                    chunk, self._limits.max_source_bytes - len(raw) + 1
                )
                raw += output
                consumed += len(chunk) - len(inflater.unconsumed_tail)
                self._enforce_limits(raw, consumed, inflater)
            raw += inflater.flush()
        except zlib.error as error:
            raise SnapshotError("archive_invalid", "archive data is not valid gzip") from error
        self._enforce_limits(raw, consumed, inflater)
        if not inflater.eof or inflater.unused_data:
            raise SnapshotError("archive_invalid", "archive is not a complete gzip stream")
        return bytes(raw)

    def _enforce_limits(
        self, raw: bytearray, consumed: int, inflater: Any
    ) -> None:
        if len(raw) > self._limits.max_source_bytes:
            raise SnapshotError(
                "input_too_large",
                f"archive expands beyond {self._limits.max_source_bytes} bytes",
            )
        if inflater.unconsumed_tail:
            raise SnapshotError(
                "input_too_large",
                f"archive expands beyond {self._limits.max_source_bytes} bytes",
            )
        if consumed and len(raw) > consumed * self._limits.max_compression_ratio:
            raise SnapshotError(
                "input_too_large",
                f"archive exceeds the compression ratio limit of "
                f"{self._limits.max_compression_ratio}:1",
            )

    def _manifest(self, raw: bytes) -> list[object]:
        try:
            manifest = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise SnapshotError("archive_invalid", "archive payload is not valid JSON") from error
        if not isinstance(manifest, list):
            raise SnapshotError("archive_invalid", "archive payload must be a JSON array")
        if len(manifest) > self._limits.max_files:
            raise SnapshotError(
                "too_many_files",
                f"archive holds {len(manifest)} files, more than the limit of "
                f"{self._limits.max_files}",
            )
        return manifest
