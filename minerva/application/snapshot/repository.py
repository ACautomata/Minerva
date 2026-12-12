from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from minerva.application.snapshot.model import Snapshot, SourceFile


class ContentStore(Protocol):
    """The shared content store: bytes keyed by their digest.

    ``find`` only answers whether the store holds bytes for a digest; there is
    deliberately no way to read content back by hash.
    """

    def find(self, digest: str) -> str | None: ...

    def store(self, digest: str, content: str) -> None: ...


class ArchiveReader(Protocol):
    """Decode a ``gzip+base64`` snapshot into the exact ``files`` array.

    Implementations enforce the transfer limits (decompressed bytes, expansion
    ratio, file count) while reading, never after materialising the payload.
    """

    def read(self, archive: Any) -> list[Any]: ...


class SnapshotReader(Protocol):
    """Validate manifests, attach resolved content, and settle inferred roots."""

    def parse(self, arguments: Mapping[str, Any], roots: Sequence[str] | None) -> Snapshot: ...

    def with_content(self, source: SourceFile, content: str) -> SourceFile: ...

    def with_resolved_roots(self, snapshot: Snapshot) -> Snapshot: ...
