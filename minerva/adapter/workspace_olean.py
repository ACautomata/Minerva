from pathlib import Path

from minerva.application.build.repository import BuildWorkspace
from minerva.application.snapshot.model import SourceFile


class WorkspaceOleanFiles:
    """Module oleans at their import paths inside a build workspace.

    A module at ``App/Util.lean`` has its olean at ``App/Util.olean`` relative
    to the workspace root, which is also the first entry of ``LEAN_PATH``. The
    compiler driver writes there (``lean -o``); this collaborator is the one
    place the rest of the build reads it back or plants a cached copy.
    """

    def read(self, workspace: BuildWorkspace, source: SourceFile) -> bytes | None:
        try:
            return self._path(workspace, source).read_bytes()
        except FileNotFoundError:
            return None

    def write(self, workspace: BuildWorkspace, source: SourceFile, olean: bytes) -> None:
        path = self._path(workspace, source)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(olean)

    def _path(self, workspace: BuildWorkspace, source: SourceFile) -> Path:
        return (workspace.root / source.path).with_suffix(".olean")
