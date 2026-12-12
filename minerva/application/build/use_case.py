import json
import os
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from typing import Any

from minerva.application.build.model import (
    BuildCancellation,
    BuildCancelled,
    BuildError,
    BuildRecord,
    BuildResult,
    BuildState,
    Diagnostic,
    DiagnosticBudget,
    ModuleCompilation,
)
from minerva.application.build.repository import (
    BuildRecordStore,
    BuildSandbox,
    BuildWorkspace,
    CompilerDriver,
)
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

    Acquisition polls the build's cancellation signal, so a queued build can
    still be cancelled without ever touching the compiler, and a cancelled
    lease is never held.
    """

    POLL_SECONDS = 0.05

    def __init__(self, configured: int | None = None) -> None:
        available = os.cpu_count() or 1
        self.limit = available if configured is None else max(1, min(available, configured))
        self._semaphore = threading.BoundedSemaphore(self.limit)

    @contextmanager
    def lease(self, cancellation: BuildCancellation) -> Iterator[None]:
        while not self._semaphore.acquire(timeout=self.POLL_SECONDS):
            if cancellation.is_cancelled():
                raise BuildCancelled()
        try:
            yield
        finally:
            self._semaphore.release()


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
        cancellation: BuildCancellation,
    ) -> ModuleCompilation:
        keys = self._cache.keys(plan, environment)
        sources = {source.module: source for source in plan.files}
        built: set[str] = set()
        blocked: set[str] = set()
        diagnostics: list[Diagnostic] = []

        for source in plan.files:
            if cancellation.is_cancelled():
                return ModuleCompilation(tuple(diagnostics), cancelled=True)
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
                source.path,
                workspace,
                environment.olean_directory,
                remaining,
                cancellation,
            )
            if run.cancelled:
                return ModuleCompilation(tuple(diagnostics), cancelled=True)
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

    ``prepare`` validates the request and settles whether content is missing;
    ``execute`` is the synchronous build itself. The concurrency slot is taken
    inside ``execute``, which always runs on the build's worker thread, so a
    request that times out waiting can never strand or leak a slot.
    """

    def __init__(
        self,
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
        self._sandbox = sandbox
        self._modules = modules
        self._limits = limits
        self._snapshot = snapshot
        self._planner = planner
        self._content = content
        self._budget = budget or DiagnosticBudget()
        self._slots = BuildSlots(max_concurrent_builds)
        self._archive = archive

    def prepare(
        self,
        arguments: Mapping[str, Any],
        roots: Sequence[str] | None,
    ) -> Snapshot | MissingContent:
        snapshot = self._snapshot.parse(self._snapshot_arguments(arguments), roots)
        self._remember_content(snapshot)
        return self._resolve_content(snapshot)

    def plan(self, snapshot: Snapshot, environment: Environment) -> BuildPlan:
        """Validate the import graph before any build is started.

        Import and cycle errors are the client's to fix, so they must come back
        synchronously from ``compile`` rather than as a failed background build.
        """
        return self._planner.plan(snapshot, environment)

    def execute(
        self,
        plan: BuildPlan,
        snapshot: Snapshot,
        environment: Environment,
        build_id: str,
        cancellation: BuildCancellation,
    ) -> BuildResult:
        with self._slots.lease(cancellation):
            deadline = time.monotonic() + self._limits.max_build_seconds
            return self._compile(
                plan, snapshot, environment, build_id, deadline, cancellation
            )

    def _snapshot_arguments(self, arguments: Mapping[str, Any]) -> Mapping[str, Any]:
        if not isinstance(arguments, Mapping) or "archive" not in arguments:
            return arguments
        if "files" in arguments:
            raise SnapshotError(
                "archive_invalid",
                "snapshot must provide exactly one of files or archive",
            )
        return {"files": self._archive.decode(arguments["archive"], self._limits)}

    def _compile(
        self,
        plan: BuildPlan,
        snapshot: Snapshot,
        environment: Environment,
        build_id: str,
        deadline: float,
        cancellation: BuildCancellation,
    ) -> BuildResult:
        with self._sandbox.create(snapshot.files, self._limits) as workspace:
            compiled = self._modules.compile(
                plan, environment, workspace, deadline, cancellation
            )

        if compiled.cancelled:
            raise BuildCancelled()

        diagnostics = list(compiled.diagnostics)
        if compiled.timed_out_file is not None:
            diagnostics = [
                Diagnostic.timeout(compiled.timed_out_file, self._limits.max_build_seconds)
            ]

        returned, dropped = self._budget.apply(diagnostics)
        return BuildResult(
            build_id=build_id,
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
        resolved = Snapshot(files=tuple(files), roots=snapshot.roots)
        return self._snapshot.with_resolved_roots(resolved)


class BuildIdentity:
    """Derive the content-addressed id of a build.

    The id covers the environment, the sorted ``(path, sha256)`` manifest, and
    the sorted roots. Identical input therefore produces the identical id on
    every replica, which is what makes retries idempotent and ``get_build``
    routable to any process.
    """

    def identity(self, environment: Environment, snapshot: Snapshot) -> str:
        manifest = {
            "environment_id": environment.environment_id,
            "files": sorted([source.path, source.digest] for source in snapshot.files),
            "roots": sorted(snapshot.roots),
        }
        canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":"))
        return sha256(canonical.encode("utf-8")).hexdigest()


class BuildJob:
    """One build this replica is executing, or is queued to execute.

    Concurrent requests for the same ``build_id`` share the job: they wait on
    ``finished`` for their own ``wait_ms`` and read the settled state. The
    ``cancellation`` event is owned by the job so a cancel reaches the worker
    whichever request submitted it.
    """

    def __init__(self, build_id: str) -> None:
        self.build_id = build_id
        self.cancellation = BuildCancellation()
        self.finished = threading.Event()
        self.state = BuildState.RUNNING
        self.result: dict[str, Any] | None = None
        self.error: str | None = None


class BuildRegistry:
    """The builds this replica is running, keyed by build id.

    Registration is atomic under one lock, so concurrent submissions of the
    same input resolve to the same job and only one worker is started. A
    settled job is forgotten: later requests read the shared build record
    instead, which keeps the registry proportional to in-flight work.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, BuildJob] = {}

    def join_or_start(self, build_id: str, start: Callable[[BuildJob], None]) -> BuildJob:
        with self._lock:
            job = self._jobs.get(build_id)
            if job is not None:
                return job
            job = BuildJob(build_id)
            self._jobs[build_id] = job
            # Starting under the registry lock makes the running record visible
            # before any request that observed this job can return ``running``.
            start(job)
            return job

    def find(self, build_id: str) -> BuildJob | None:
        with self._lock:
            return self._jobs.get(build_id)

    def forget(self, build_id: str) -> None:
        with self._lock:
            self._jobs.pop(build_id, None)


class BuildLifecycle:
    """The externally visible lifecycle of one build.

    ``compile`` settles ``need_content`` first, then either joins an existing
    build for the same id or starts one on a worker thread, and waits up to
    ``wait_ms`` for it. ``get_build`` answers from the worker when this replica
    owns it and from the shared record otherwise. ``cancel_build`` signals the
    worker, kills the compiler's process group, and leaves a cancelled record
    behind.

    Every submission runs a build: a repeated input is answered from the shared
    module cache rather than from a previously stored record, so the result
    always reflects the environment as it is now, and a cancelled input can be
    submitted again. The record is the published result identifiers see through
    ``get_build``.

    The import graph is validated synchronously before the worker starts, so a
    snapshot the client must fix never consumes a build.
    """

    CANCEL_SETTLE_SECONDS = 2.0

    def __init__(
        self,
        compiler: CompileSnapshot,
        environment: EnvironmentRepository,
        records: BuildRecordStore,
        identity: BuildIdentity | None = None,
    ) -> None:
        self._compiler = compiler
        self._environment = environment
        self._records = records
        self._identity = identity or BuildIdentity()
        self._builds = BuildRegistry()

    def compile(
        self,
        arguments: Mapping[str, Any],
        roots: Sequence[str] | None,
        wait_ms: int,
    ) -> dict[str, Any]:
        snapshot = self._compiler.prepare(arguments, roots)
        if isinstance(snapshot, MissingContent):
            return snapshot.to_dict()

        environment = self._environment.current()
        plan = self._compiler.plan(snapshot, environment)
        build_id = self._identity.identity(environment, snapshot)

        def start(job: BuildJob) -> None:
            self._start(job, plan, snapshot, environment)

        job = self._builds.join_or_start(build_id, start)
        if not job.finished.wait(max(0, wait_ms) / 1000):
            return {"status": "running", "build_id": build_id}
        return self._settled(job)

    def get(self, build_id: str) -> dict[str, Any]:
        job = self._builds.find(build_id)
        if job is not None and job.finished.is_set():
            return self._settled(job)
        record = self._records.load(build_id)
        if record is None:
            raise BuildError("build_not_found", f"no build with id {build_id!r}")
        return self._record_payload(record)

    def cancel(self, build_id: str) -> dict[str, str]:
        job = self._builds.find(build_id)
        if job is not None and not job.finished.is_set():
            job.cancellation.cancel()
            self._cancel_record(build_id)
            job.finished.wait(self.CANCEL_SETTLE_SECONDS)
            return {"status": "cancelled"}
        record = self._records.load(build_id)
        if record is not None and record.state is BuildState.RUNNING:
            # A running record with no local worker belongs to another replica;
            # writing the cancelled record is the cross-process signal it
            # observes before settling its own job.
            self._records.save(BuildRecord(build_id, BuildState.CANCELLED))
            return {"status": "cancelled"}
        # Completed, already cancelled, or never existed: nothing to stop. A
        # cancel racing a finishing build is a no-op, deliberately reported as
        # not_found so the caller sees that it did not stop anything.
        return {"status": "not_found"}

    def _start(
        self,
        job: BuildJob,
        plan: BuildPlan,
        snapshot: Snapshot,
        environment: Environment,
    ) -> None:
        """Publish the running record and spawn the worker.

        Runs under the registry lock, so the record is on disk before any
        request that could observe this job returns ``running``.
        """
        self._records.save(BuildRecord(job.build_id, BuildState.RUNNING))
        threading.Thread(
            target=self._work,
            args=(job, plan, snapshot, environment),
            name=f"build-{job.build_id[:12]}",
            daemon=True,
        ).start()

    def _work(
        self,
        job: BuildJob,
        plan: BuildPlan,
        snapshot: Snapshot,
        environment: Environment,
    ) -> None:
        try:
            result = self._compiler.execute(
                plan, snapshot, environment, job.build_id, job.cancellation
            )
        except BuildCancelled:
            self._finish(job, BuildRecord(job.build_id, BuildState.CANCELLED))
            return
        except BaseException as error:  # the worker must always settle the job
            self._finish(job, BuildRecord(job.build_id, BuildState.ERROR, error=repr(error)))
            return

        if job.cancellation.is_cancelled():
            self._finish(job, BuildRecord(job.build_id, BuildState.CANCELLED))
            return
        current = self._records.load(job.build_id)
        if current is not None and current.state is BuildState.CANCELLED:
            # A replica without a local worker cancelled this id while the
            # build was running. Its record wins over our result.
            self._finish(job, current)
            return
        self._finish(
            job,
            BuildRecord(job.build_id, BuildState.DONE, result=result.to_dict()),
        )

    def _cancel_record(self, build_id: str) -> None:
        current = self._records.load(build_id)
        if current is not None and current.state is not BuildState.RUNNING:
            return
        self._records.save(BuildRecord(build_id, BuildState.CANCELLED))

    def _finish(self, job: BuildJob, record: BuildRecord) -> None:
        self._records.save(record)
        self._adopt(job, record)
        self._builds.forget(job.build_id)

    def _adopt(self, job: BuildJob, record: BuildRecord) -> None:
        """Publish a settled record on the job. Never touches the registry lock:
        ``_start`` calls it while that lock is held."""
        job.state = record.state
        job.result = record.result
        job.error = record.error
        job.finished.set()

    def _settled(self, job: BuildJob) -> dict[str, Any]:
        if job.state is BuildState.DONE and job.result is not None:
            return job.result
        if job.state is BuildState.CANCELLED:
            raise BuildError("build_cancelled", f"build {job.build_id!r} was cancelled")
        raise BuildError("internal", job.error or "the build failed internally")

    def _record_payload(self, record: BuildRecord) -> dict[str, Any]:
        if record.state is BuildState.DONE and record.result is not None:
            return record.result
        if record.state is BuildState.CANCELLED:
            raise BuildError("build_cancelled", f"build {record.build_id!r} was cancelled")
        if record.state is BuildState.ERROR:
            raise BuildError("internal", record.error or "the build failed internally")
        return {"status": "running", "build_id": record.build_id}
