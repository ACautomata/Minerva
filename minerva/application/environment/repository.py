from pathlib import Path
from typing import Protocol

from minerva.application.environment.model import Environment


class EnvironmentProbe(Protocol):
    """Facts the inner layer needs from the host's Lean toolchain."""

    def lean_version(self) -> str: ...

    def olean_directory(self) -> Path: ...

    def modules(self) -> frozenset[str]: ...


class EnvironmentRepository(Protocol):
    def current(self) -> Environment: ...
