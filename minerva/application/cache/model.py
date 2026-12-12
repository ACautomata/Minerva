from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from minerva.application.build.model import Diagnostic


@dataclass(frozen=True)
class ModuleKey:
    """One snapshot module and the cache key its olean is stored under."""

    module: str
    key: str


@dataclass(frozen=True)
class ModuleKeys:
    """Every planned module's cache key, resolved in dependency order."""

    entries: tuple[ModuleKey, ...]

    def key_for(self, module: str) -> str:
        for entry in self.entries:
            if entry.module == module:
                return entry.key
        raise KeyError(module)

    def as_mapping(self) -> Mapping[str, str]:
        return {entry.module: entry.key for entry in self.entries}


@dataclass(frozen=True)
class CachedModule:
    """A stored olean plus the diagnostics its build produced.

    Replaying the diagnostics together with the artifact is what makes a cache
    hit indistinguishable from a real compile: warnings and ``sorry`` counts
    survive without ever running the compiler.
    """

    key: str
    olean: bytes
    diagnostics: Sequence[Diagnostic]
