import json
from collections.abc import Mapping, Sequence
from hashlib import sha256
from typing import Any

from minerva.application.build.model import BuildResult, Diagnostic, DiagnosticBudget
from minerva.application.build.repository import BuildSandbox, CompilerDriver
from minerva.application.environment.model import Environment
from minerva.application.environment.repository import EnvironmentRepository
from minerva.application.graph.use_case import PlanBuild
from minerva.application.snapshot.model import MissingContent, Snapshot, SourceFile
from minerva.application.snapshot.repository import ContentLookup
from minerva.application.snapshot.use_case import SnapshotParser


class CompileSnapshot:
    """Compile the modules reachable from a snapshot's roots in a fresh sandbox."""

    def __init__(
        self,
        environment: EnvironmentRepository,
        sandbox: BuildSandbox,
        compiler: CompilerDriver,
        snapshot: SnapshotParser,
        planner: PlanBuild,
        content: ContentLookup,
        budget: DiagnosticBudget | None = None,
    ) -> None:
        self._environment = environment
        self._sandbox = sandbox
        self._compiler = compiler
        self._snapshot = snapshot
        self._planner = planner
        self._content = content
        self._budget = budget or DiagnosticBudget()

    def execute(
        self,
        arguments: Mapping[str, Any],
        roots: Sequence[str] | None,
    ) -> BuildResult | MissingContent:
        snapshot = self._snapshot.parse(arguments, roots)
        resolved = self._resolve_content(snapshot)
        if isinstance(resolved, MissingContent):
            return resolved

        environment = self._environment.current()
        plan = self._planner.plan(resolved, environment)
        diagnostics: list[Diagnostic] = []
        with self._sandbox.create(resolved.files) as workspace:
            for source in plan.files:
                run = self._compiler.compile(source.path, workspace.root, environment.olean_directory)
                diagnostics.extend(Diagnostic.from_lean(raw, source.path) for raw in run.diagnostics)

        returned, dropped = self._budget.apply(diagnostics)
        return BuildResult(
            build_id=self._build_id(environment, resolved),
            environment_id=environment.environment_id,
            ok=not any(diagnostic.is_error() for diagnostic in diagnostics),
            sorry_count=sum(1 for diagnostic in diagnostics if diagnostic.is_sorry()),
            diagnostics=returned,
            dropped=dropped,
        )

    def _resolve_content(self, snapshot: Snapshot) -> Snapshot | MissingContent:
        files: list[SourceFile] = []
        missing: list[str] = []
        for source in snapshot.files:
            if not source.is_content_less():
                files.append(source)
                continue
            content = self._content.find(source.digest)
            if content is None:
                missing.append(source.path)
                files.append(source)
            else:
                files.append(self._snapshot.with_content(source, content))
        if missing:
            return MissingContent(paths=tuple(missing))
        return Snapshot(files=tuple(files), roots=snapshot.roots)

    def _build_id(self, environment: Environment, snapshot: Snapshot) -> str:
        manifest = {
            "environment_id": environment.environment_id,
            "files": sorted(
                [source.path, source.digest] for source in snapshot.files
            ),
            "roots": sorted(snapshot.roots),
        }
        canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":"))
        return sha256(canonical.encode("utf-8")).hexdigest()
