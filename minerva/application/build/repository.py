from collections.abc import Sequence
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Protocol

from minerva.application.build.model import (
    CompilerRun,
    SandboxCapabilities,
    SandboxPolicy,
)
from minerva.application.environment.model import Limits
from minerva.application.snapshot.model import SourceFile


class BuildWorkspace(Protocol):
    root: Path
    policy: SandboxPolicy


class BuildSandbox(Protocol):
    capabilities: SandboxCapabilities

    def create(
        self,
        files: Sequence[SourceFile],
        limits: Limits,
    ) -> AbstractContextManager[BuildWorkspace]: ...


class CompilerDriver(Protocol):
    def compile(
        self,
        source_path: str,
        workspace: BuildWorkspace,
        olean_directory: Path,
        timeout_seconds: float,
    ) -> CompilerRun: ...
