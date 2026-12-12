import json
import os
import tempfile
from collections.abc import Sequence
from pathlib import Path

from minerva.application.build.model import Diagnostic
from minerva.application.cache.model import CachedModule

SHA256_HEX_LENGTH = 64
HEX_DIGITS = frozenset("0123456789abcdef")


class FileOleanStore:
    """Per-module oleans on the shared cache filesystem.

    Layout: ``<cache>/olean/<environment_id>/<key[:2]>/<key>.olean`` with the
    module's diagnostics in ``<key>.json`` beside it. Both files are written to
    a temporary name and renamed into place, so a concurrent reader never sees a
    half-written artifact; a reader that finds only one of the two treats the
    entry as absent and recompiles.
    """

    def __init__(self, cache_dir: Path) -> None:
        self._root = cache_dir / "olean"

    def find(self, environment_id: str, key: str) -> CachedModule | None:
        olean_path = self._path(environment_id, key, ".olean")
        metadata_path = self._path(environment_id, key, ".json")
        try:
            olean = olean_path.read_bytes()
            payload = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return None
        diagnostics = tuple(Diagnostic.from_dict(item) for item in payload["diagnostics"])
        return CachedModule(key=key, olean=olean, diagnostics=diagnostics)

    def store(
        self,
        environment_id: str,
        key: str,
        olean: bytes,
        diagnostics: Sequence[Diagnostic],
    ) -> None:
        olean_path = self._path(environment_id, key, ".olean")
        metadata_path = self._path(environment_id, key, ".json")
        if olean_path.exists() and metadata_path.exists():
            return
        olean_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "diagnostics": [diagnostic.to_dict() for diagnostic in diagnostics],
        }
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        self._write(olean_path, olean)
        self._write(metadata_path, canonical.encode("utf-8"))

    def _write(self, path: Path, payload: bytes) -> None:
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

    def _path(self, environment_id: str, key: str, suffix: str) -> Path:
        self._require_digest(environment_id)
        self._require_digest(key)
        return self._root / environment_id / key[:2] / f"{key}{suffix}"

    def _require_digest(self, value: str) -> None:
        if len(value) != SHA256_HEX_LENGTH or any(
            character not in HEX_DIGITS for character in value
        ):
            raise ValueError(f"not a sha256 digest: {value!r}")
