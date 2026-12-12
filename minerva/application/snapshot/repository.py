from typing import Protocol


class ContentLookup(Protocol):
    """Answer whether the shared content store holds bytes for a digest."""

    def find(self, digest: str) -> str | None: ...


class ContentStore(ContentLookup, Protocol):
    """The write side of the shared content store: bytes keyed by their digest."""

    def store(self, digest: str, content: str) -> None: ...
