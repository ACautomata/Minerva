from typing import Any, Protocol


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
