import json
from hashlib import sha256

from minerva.application.build.model import BuildResult, Diagnostic, DiagnosticBudget
from minerva.application.build.repository import BuildSandbox, CompilerDriver
from minerva.application.environment.model import Environment
from minerva.application.environment.repository import EnvironmentRepository
from minerva.application.snapshot.model import Snapshot


class CompileSnapshot:
    """Compile every file in a snapshot in a fresh sandbox and shape the result."""

    def __init__(
        self,
        environment: EnvironmentRepository,
        sandbox: BuildSandbox,
        compiler: CompilerDriver,
        budget: DiagnosticBudget | None = None,
    ) -> None:
        self._environment = environment
        self._sandbox = sandbox
        self._compiler = compiler
        self._budget = budget or DiagnosticBudget()

    def execute(self, snapshot: Snapshot) -> BuildResult:
        environment = self._environment.current()
        diagnostics: list[Diagnostic] = []
        with self._sandbox.create(snapshot.files) as workspace:
            for source in snapshot.files:
                run = self._compiler.compile(source.path, workspace.root, environment.olean_directory)
                diagnostics.extend(Diagnostic.from_lean(raw, source.path) for raw in run.diagnostics)

        returned, dropped = self._budget.apply(diagnostics)
        return BuildResult(
            build_id=self._build_id(environment, snapshot),
            environment_id=environment.environment_id,
            ok=not any(diagnostic.is_error() for diagnostic in diagnostics),
            sorry_count=sum(1 for diagnostic in diagnostics if diagnostic.is_sorry()),
            diagnostics=returned,
            dropped=dropped,
        )

    def _build_id(self, environment: Environment, snapshot: Snapshot) -> str:
        manifest = {
            "environment_id": environment.environment_id,
            "files": sorted(
                [source.path, source.digest()] for source in snapshot.files
            ),
            "roots": sorted(snapshot.roots),
        }
        canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":"))
        return sha256(canonical.encode("utf-8")).hexdigest()
