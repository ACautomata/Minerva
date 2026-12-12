from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from hashlib import sha256
from typing import Any


class SnapshotError(Exception):
    """A rejected snapshot argument, carrying a stable protocol error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class SourceFile:
    path: str
    content: str

    def digest(self) -> str:
        return sha256(self.content.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Snapshot:
    files: tuple[SourceFile, ...]
    roots: tuple[str, ...] = ()

    @classmethod
    def from_arguments(cls, snapshot: Mapping[str, Any], roots: Sequence[str] | None) -> "Snapshot":
        entries = snapshot.get("files")
        if not isinstance(entries, Sequence) or isinstance(entries, (str, bytes)):
            raise SnapshotError("missing_digest", "snapshot must provide a files list")
        files: list[SourceFile] = []
        for entry in entries:
            if not isinstance(entry, Mapping):
                raise SnapshotError("missing_digest", "each snapshot file must be an object")
            path = entry.get("path")
            content = entry.get("content")
            if not isinstance(path, str) or not path:
                raise SnapshotError("path_invalid", "each snapshot file needs a non-empty path")
            if not isinstance(content, str):
                raise SnapshotError("missing_digest", f"file {path!r} needs inline content")
            files.append(SourceFile(path=path, content=content))
        return cls(files=tuple(files), roots=tuple(roots or ()))
