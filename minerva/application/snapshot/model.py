from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class SourceFile:
    """One manifest entry, normalized into a Lean module.

    ``content`` is ``None`` for a manifest entry that only carried a digest:
    its bytes must be fetched from the shared content store before the file can
    be compiled or its imports analysed.
    """

    path: str
    module: str
    content: str | None
    digest: str
    imports: tuple[str, ...] = ()

    def is_content_less(self) -> bool:
        return self.content is None


@dataclass(frozen=True)
class Snapshot:
    """Validated snapshot files and their roots.

    ``roots`` is ``None`` until every file's imports are known: a digest-only
    entry carries no bytes, so roots can only be inferred after its content has
    been resolved. A snapshot handed to the planner always has concrete roots.
    """

    files: tuple[SourceFile, ...]
    roots: tuple[str, ...] | None


@dataclass(frozen=True)
class MissingContent:
    """The ``need_content`` answer: manifest entries whose bytes are not known yet."""

    paths: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {"status": "need_content", "missing": list(self.paths)}
