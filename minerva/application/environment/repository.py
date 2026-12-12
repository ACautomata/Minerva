from pathlib import Path
from typing import Protocol

from minerva.application.environment.model import Environment


class EnvironmentProbe(Protocol):
    """Facts the inner layer needs from the host's Lean toolchain."""

    def lean_version(self) -> str: ...

    def olean_directory(self) -> Path: ...

    def available_module_roots(self) -> frozenset[str]: ...


class EnvironmentRepository(Protocol):
    def current(self) -> Environment: ...


class OleanEnvironmentStore(Protocol):
    """The shared olean cache seen as a set of per-environment trees.

    Used only by environment retention: enumerate the environments the cache
    holds, ask when one was last written, and discard a whole tree.
    """

    def environment_ids(self) -> tuple[str, ...]: ...

    def newest_modification(self, environment_id: str) -> float | None: ...

    def remove_environment(self, environment_id: str) -> None: ...
