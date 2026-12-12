from collections.abc import Sequence
from typing import Protocol

from minerva.application.build.model import Diagnostic
from minerva.application.cache.model import CachedModule


class OleanCache(Protocol):
    """The shared per-module olean store, keyed by the module cache key.

    The key already carries the environment, so the environment is passed
    separately only to place the artifact under its directory in the layout.
    """

    def find(self, environment_id: str, key: str) -> CachedModule | None: ...

    def store(
        self,
        environment_id: str,
        key: str,
        olean: bytes,
        diagnostics: Sequence[Diagnostic],
    ) -> None: ...
