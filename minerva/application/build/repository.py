from collections.abc import Sequence
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Protocol

from minerva.application.build.model import (
    BuildCancellation,
    BuildRecord,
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
        cancellation: BuildCancellation,
    ) -> CompilerRun: ...


class BuildRecordStore(Protocol):
    """The shared build records, keyed by the content-derived build id.

    A record is written once when a build starts and again when it settles, so
    any replica can answer ``get_build`` without sticky routing. Writers must be
    atomic: a reader never observes a half-written record.
    """

    def save(self, record: BuildRecord) -> None: ...

    def load(self, build_id: str) -> BuildRecord | None: ...
