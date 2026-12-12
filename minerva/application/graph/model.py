from dataclasses import dataclass

from minerva.application.snapshot.model import SourceFile


@dataclass(frozen=True)
class ModuleNode:
    """A snapshot module and the snapshot modules it imports."""

    source: SourceFile
    dependencies: tuple[str, ...]


@dataclass(frozen=True)
class BuildPlan:
    """The modules a build compiles, in dependency order."""

    files: tuple[SourceFile, ...]

    def is_empty(self) -> bool:
        return not self.files
