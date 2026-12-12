import json
import os
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from hashlib import sha256
from typing import Any

from minerva.application.build.model import BuildResult, Diagnostic, DiagnosticBudget
from minerva.application.build.repository import BuildSandbox, CompilerDriver
from minerva.application.environment.model import Environment, Limits
from minerva.application.environment.repository import EnvironmentRepository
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
        compiler: CompilerDriver,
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
        self._compiler = compiler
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
        diagnostics: list[Diagnostic] = []
        timed_out_file = ""
        with self._sandbox.create(snapshot.files, self._limits) as workspace:
            for source in plan.files:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out_file = source.path
                    break
                run = self._compiler.compile(
                    source.path, workspace, environment.olean_directory, remaining
                )
                if run.timed_out:
                    timed_out_file = source.path
                    break
                diagnostics.extend(
                    Diagnostic.from_lean(raw, source.path) for raw in run.diagnostics
                )

        if timed_out_file:
            diagnostics = [Diagnostic.timeout(timed_out_file, self._limits.max_build_seconds)]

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
