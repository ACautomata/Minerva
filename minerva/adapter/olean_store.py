import json
import os
import shutil
import tempfile
from collections.abc import Sequence
from pathlib import Path

from minerva.application.cache.model import CachedModule
from minerva.application.diagnostics.model import Diagnostic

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

    def find(
        self,
        environment_id: str,
        key: str,
        module: str,
        source_path: str,
    ) -> CachedModule | None:
        olean_path = self._path(environment_id, key, ".olean")
        metadata_path = self._path(environment_id, key, ".json")
        try:
            olean = olean_path.read_bytes()
            payload = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return None
        if not isinstance(payload, dict) or not isinstance(payload.get("diagnostics"), list):
            return None
        if payload.get("module") != module or payload.get("path") != source_path:
            # Byte-identical modules may share a key; an olean is only valid
            # for the module (and diagnostic path) that produced it.
            return None
        try:
            diagnostics = tuple(Diagnostic.from_dict(item) for item in payload["diagnostics"])
        except (KeyError, TypeError, ValueError):
            return None
        return CachedModule(key=key, olean=olean, diagnostics=diagnostics)

    def store(
        self,
        environment_id: str,
        key: str,
        module: str,
        source_path: str,
        olean: bytes,
        diagnostics: Sequence[Diagnostic],
    ) -> None:
        olean_path = self._path(environment_id, key, ".olean")
        metadata_path = self._path(environment_id, key, ".json")
        if olean_path.exists() and metadata_path.exists():
            return
        olean_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "module": module,
            "path": source_path,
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
        if not self._is_digest(value):
            raise ValueError(f"not a sha256 digest: {value!r}")

    def _is_digest(self, value: str) -> bool:
        return len(value) == SHA256_HEX_LENGTH and all(
            character in HEX_DIGITS for character in value
        )

    def environment_ids(self) -> tuple[str, ...]:
        """Every environment tree the shared cache currently holds."""
        if not self._root.is_dir():
            return ()
        return tuple(
            sorted(
                entry.name
                for entry in self._root.iterdir()
                if entry.is_dir() and self._is_digest(entry.name)
            )
        )

    def newest_modification(self, environment_id: str) -> float | None:
        """The most recent modification anywhere in one environment's tree."""
        self._require_digest(environment_id)
        directory = self._root / environment_id
        if not directory.is_dir():
            return None
        newest: float | None = None
        for path in (directory, *directory.rglob("*")):
            try:
                modified = path.stat().st_mtime
            except FileNotFoundError:
                continue
            newest = modified if newest is None else max(newest, modified)
        return newest

    def remove_environment(self, environment_id: str) -> None:
        self._require_digest(environment_id)
        shutil.rmtree(self._root / environment_id, ignore_errors=True)
