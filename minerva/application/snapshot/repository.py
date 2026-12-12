from typing import Protocol


class ContentLookup(Protocol):
    """Answer whether the shared content store holds bytes for a digest."""

    def find(self, digest: str) -> str | None: ...
