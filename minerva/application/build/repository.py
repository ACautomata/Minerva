from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, Protocol

from minerva.application.build.model import (
    BuildCancellation,
    BuildRecord,
    BuildResult,
    CompilerRun,
    ModuleCompilation,
    SandboxCapabilities,
    SandboxPolicy,
)
from minerva.application.environment.model import Environment, Limits
from minerva.application.graph.model import BuildPlan
from minerva.application.snapshot.model import MissingContent, Snapshot, SourceFile


class BuildWorkspace(Protocol):
    root: Path
    policy: SandboxPolicy


class WorkspaceOleans(Protocol):
    """The module oleans a build reads from and writes into its workspace.

    ``read`` answers ``None`` when the compiler produced nothing at the
    module's import path; ``write`` places a cached olean where a downstream
    module's ``import`` will find it.
    """

    def read(self, workspace: BuildWorkspace, source: SourceFile) -> bytes | None: ...

    def write(self, workspace: BuildWorkspace, source: SourceFile, olean: bytes) -> None: ...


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


class ModuleCompiler(Protocol):
    """Compile a plan's modules in order, reusing cached oleans."""

    def compile(
        self,
        plan: BuildPlan,
        environment: Environment,
        workspace: BuildWorkspace,
        deadline: float,
        cancellation: BuildCancellation,
    ) -> ModuleCompilation: ...


class SnapshotCompiler(Protocol):
    """The synchronous build pipeline behind the asynchronous lifecycle."""

    def prepare(
        self, arguments: Mapping[str, Any], roots: Sequence[str] | None
    ) -> Snapshot | MissingContent: ...

    def plan(self, snapshot: Snapshot, environment: Environment) -> BuildPlan: ...

    def execute(
        self,
        plan: BuildPlan,
        snapshot: Snapshot,
        environment: Environment,
        build_id: str,
        cancellation: BuildCancellation,
    ) -> BuildResult: ...


class BuildIdentitySource(Protocol):
    """Derive the content-addressed id shared by every replica."""

    def identity(self, environment: Environment, snapshot: Snapshot) -> str: ...


class BuildRecordStore(Protocol):
    """The shared build records, keyed by the content-derived build id.

    A record is written once when a build starts and again when it settles, so
    any replica can answer ``get_build`` without sticky routing. Writers must be
    atomic: a reader never observes a half-written record.
    """

    def save(self, record: BuildRecord) -> None: ...

    def load(self, build_id: str) -> BuildRecord | None: ...


class BuildService(Protocol):
    """The build lifecycle as the MCP tool surface consumes it."""

    def compile(
        self,
        arguments: Mapping[str, Any],
        roots: Sequence[str] | None,
        wait_ms: int,
    ) -> dict[str, Any]: ...

    def get(self, build_id: str) -> dict[str, Any]: ...

    def cancel(self, build_id: str) -> dict[str, str]: ...
