import json
import os
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from typing import Any

from minerva.application.build.model import (
    BuildResult,
    Diagnostic,
    DiagnosticBudget,
    ModuleCompilation,
)
from minerva.application.build.repository import BuildSandbox, BuildWorkspace, CompilerDriver
from minerva.application.cache.use_case import ModuleCache
from minerva.application.environment.model import Environment, Limits
from minerva.application.environment.repository import EnvironmentRepository
from minerva.application.graph.model import BuildPlan
from minerva.application.graph.use_case import PlanBuild
from minerva.application.snapshot.archive import ArchiveDecoder
from minerva.application.snapshot.model import MissingContent, Snapshot, SnapshotError, SourceFile
from minerva.application.snapshot.repository import ContentStore
from minerva.application.snapshot.use_case import SnapshotParser


class BuildSlots:
    """Caps concurrent builds and queues the excess instead of rejecting it.

    The cap is ``min(cpu_count, configured)``; ``configured=None`` means the CPU
    count. The gateway runs tool calls in worker threads, so a bounded
    semaphore is the natural primitive: a build that cannot get a slot blocks
    until one frees up. Queue wait does not consume the build's wall clock.
    """

    def __init__(self, configured: int | None = None) -> None:
        available = os.cpu_count() or 1
        self.limit = available if configured is None else max(1, min(available, configured))
        self._semaphore = threading.BoundedSemaphore(self.limit)

    @contextmanager
    def lease(self) -> Iterator[None]:
        with self._semaphore:
            yield


class CompileModules:
    """Compile a plan's modules one by one, reusing cached oleans.

    Modules arrive in the planner's topological order. A module whose own cache
    key hits -- and whose dependencies are all present in the workspace -- is
    satisfied by materialising the cached olean at its import path and replaying
    its stored diagnostics; the compiler is never invoked. Otherwise the module
    is compiled and, if it produced no error, its olean and diagnostics are
    persisted under the key.

    A module with an error diagnostic is not cached. Its transitive dependents
    are not compiled and record nothing: their imports cannot be satisfied.
    """

    def __init__(self, compiler: CompilerDriver, cache: ModuleCache) -> None:
        self._compiler = compiler
        self._cache = cache

    def compile(
        self,
        plan: BuildPlan,
        environment: Environment,
        workspace: BuildWorkspace,
        deadline: float,
    ) -> ModuleCompilation:
        keys = self._cache.keys(plan, environment)
        sources = {source.module: source for source in plan.files}
        built: set[str] = set()
        blocked: set[str] = set()
        diagnostics: list[Diagnostic] = []

        for source in plan.files:
            module = source.module
            dependencies = [name for name in source.imports if name in sources]
            if any(dependency in blocked for dependency in dependencies):
                blocked.add(module)
                continue

            key = keys.key_for(module)
            cached = self._cache.find(environment, key, source)
            if cached is not None and all(dependency in built for dependency in dependencies):
                self._materialise(workspace, source, cached.olean)
                diagnostics.extend(cached.diagnostics)
                built.add(module)
                continue

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return ModuleCompilation(tuple(diagnostics), source.path)
            run = self._compiler.compile(
                source.path, workspace, environment.olean_directory, remaining
            )
            if run.timed_out:
                return ModuleCompilation(tuple(diagnostics), source.path)

            produced = tuple(Diagnostic.from_lean(raw, source.path) for raw in run.diagnostics)
            diagnostics.extend(produced)
            if run.exit_code != 0 or any(item.is_error() for item in produced):
                blocked.add(module)
                continue

            artifact = self._artifact(workspace, source)
            if artifact is not None:
                self._cache.store(environment, key, source, artifact, produced)
            built.add(module)

        return ModuleCompilation(tuple(diagnostics))

    def _artifact(self, workspace: BuildWorkspace, source: SourceFile) -> bytes | None:
        path = self._olean_path(workspace, source)
        try:
            return path.read_bytes()
        except FileNotFoundError:
            return None

    def _materialise(self, workspace: BuildWorkspace, source: SourceFile, olean: bytes) -> None:
        path = self._olean_path(workspace, source)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(olean)

    def _olean_path(self, workspace: BuildWorkspace, source: SourceFile) -> Path:
        return (workspace.root / source.path).with_suffix(".olean")


class CompileSnapshot:
    """Compile the modules reachable from a snapshot's roots in a fresh sandbox.

    A build gets one wall-clock deadline for all of its files. Each compiler run
    receives the remaining budget; when it expires the driver kills the whole
    process group and the build reports exactly one timeout diagnostic.
    """

    def __init__(
        self,
        environment: EnvironmentRepository,
        sandbox: BuildSandbox,
        modules: CompileModules,
        limits: Limits,
        snapshot: SnapshotParser,
        planner: PlanBuild,
        content: ContentStore,
        archive: ArchiveDecoder,
        budget: DiagnosticBudget | None = None,
        max_concurrent_builds: int | None = None,
    ) -> None:
        self._environment = environment
        self._sandbox = sandbox
        self._modules = modules
        self._limits = limits
        self._snapshot = snapshot
        self._planner = planner
        self._content = content
        self._budget = budget or DiagnosticBudget()
        self._slots = BuildSlots(max_concurrent_builds)
        self._archive = archive

    def execute(
        self,
        arguments: Mapping[str, Any],
        roots: Sequence[str] | None,
    ) -> BuildResult | MissingContent:
        snapshot = self._snapshot.parse(self._snapshot_arguments(arguments), roots)
        self._remember_content(snapshot)
        resolved = self._resolve_content(snapshot)
        if isinstance(resolved, MissingContent):
            return resolved

        environment = self._environment.current()
        with self._slots.lease():
            return self._compile(resolved, environment)

    def _snapshot_arguments(self, arguments: Mapping[str, Any]) -> Mapping[str, Any]:
        if not isinstance(arguments, Mapping) or "archive" not in arguments:
            return arguments
        if "files" in arguments:
            raise SnapshotError(
                "archive_invalid",
                "snapshot must provide exactly one of files or archive",
            )
        return {"files": self._archive.decode(arguments["archive"], self._limits)}

    def _compile(self, snapshot: Snapshot, environment: Environment) -> BuildResult:
        deadline = time.monotonic() + self._limits.max_build_seconds
        plan = self._planner.plan(snapshot, environment)
        with self._sandbox.create(snapshot.files, self._limits) as workspace:
            compiled = self._modules.compile(plan, environment, workspace, deadline)

        diagnostics = list(compiled.diagnostics)
        if compiled.timed_out_file is not None:
            diagnostics = [
                Diagnostic.timeout(compiled.timed_out_file, self._limits.max_build_seconds)
            ]

        returned, dropped = self._budget.apply(diagnostics)
        return BuildResult(
            build_id=self._build_id(environment, snapshot),
            environment_id=environment.environment_id,
            ok=not any(diagnostic.is_error() for diagnostic in diagnostics),
            sorry_count=sum(1 for diagnostic in diagnostics if diagnostic.is_sorry()),
            diagnostics=returned,
            dropped=dropped,
        )

    def _remember_content(self, snapshot: Snapshot) -> None:
        """Persist every inline entry, even when this round still lacks others.

        Partial uploads are normal: each round carries the complete manifest but
        only some contents, so content must be kept as soon as it is valid.
        """
        for source in snapshot.files:
            if source.content is not None:
                self._content.store(source.digest, source.content)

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
