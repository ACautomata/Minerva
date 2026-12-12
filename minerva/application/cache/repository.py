from collections.abc import Sequence
from typing import Protocol

from minerva.application.diagnostics.model import Diagnostic
from minerva.application.cache.model import CachedModule


class OleanCache(Protocol):
    """The shared per-module olean store, keyed by the module cache key.

    A stored entry also records the module (and source path) it was built for.
    Two distinct modules can share a key when their sources and imports are
    byte-identical, but a Lean olean embeds its own module name, so such an
    entry must only satisfy the module that produced it.
    """

    def find(
        self,
        environment_id: str,
        key: str,
        module: str,
        source_path: str,
    ) -> CachedModule | None: ...

    def store(
        self,
        environment_id: str,
        key: str,
        module: str,
        source_path: str,
        olean: bytes,
        diagnostics: Sequence[Diagnostic],
    ) -> None: ...
