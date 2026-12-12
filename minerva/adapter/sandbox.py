import tempfile
from collections.abc import Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path

from minerva.application.build.repository import BuildWorkspace
from minerva.application.snapshot.model import SourceFile


class TemporaryWorkspace:
    def __init__(self, root: Path) -> None:
        self.root = root


class TemporaryBuildSandbox:
    """A fresh temporary directory per build, destroyed when the build ends."""

    def create(self, files: Sequence[SourceFile]) -> AbstractContextManager[BuildWorkspace]:
        return self._workspace(files)

    @contextmanager
    def _workspace(self, files: Sequence[SourceFile]) -> Iterator[TemporaryWorkspace]:
        with tempfile.TemporaryDirectory(prefix="minerva-build-") as directory:
            root = Path(directory).resolve()
            for source in files:
                destination = (root / source.path).resolve()
                if not destination.is_relative_to(root):
                    raise ValueError(f"source path {source.path!r} escapes the build sandbox")
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_text(source.content, encoding="utf-8")
            yield TemporaryWorkspace(root)
