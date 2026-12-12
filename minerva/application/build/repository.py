from collections.abc import Sequence
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Protocol

from minerva.application.build.model import CompilerRun
from minerva.application.snapshot.model import SourceFile


class BuildWorkspace(Protocol):
    root: Path


class BuildSandbox(Protocol):
    def create(self, files: Sequence[SourceFile]) -> AbstractContextManager[BuildWorkspace]: ...


class CompilerDriver(Protocol):
    def compile(
        self,
        source_path: str,
        workspace_root: Path,
        olean_directory: Path,
    ) -> CompilerRun: ...
