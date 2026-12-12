import threading
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from minerva.application.diagnostics.model import Diagnostic, RawDiagnostic


@dataclass(frozen=True)
class SandboxCapabilities:
    """Isolation guarantees a sandbox backend can actually enforce.

    ``network_isolation`` is an empty network namespace; ``unprivileged_uid``
    means compiler processes never run as root; ``read_only_environment`` means
    everything outside the per-build workspace is mounted read-only;
    ``cgroup_limits`` means CPU, memory and PID limits come from a cgroup v2
    hierarchy rather than only from rlimits (which remain the fallback).
    """

    network_isolation: bool
    unprivileged_uid: bool
    read_only_environment: bool = False
    cgroup_limits: bool = False


@dataclass(frozen=True)
class SandboxPolicy:
    """How a compiler process is confined inside one build workspace.

    The policy is data only; the compiler driver interprets it. ``launcher`` is
    an executable prefix (for example ``bwrap --unshare-net ...``) prepended to
    every compiler command; it already carries the workspace paths. ``run_as_uid``
    and ``run_as_gid`` ask the driver to drop privileges before ``exec`` (used
    when the server itself runs as root). ``max_memory_bytes`` and
    ``max_cpu_seconds`` are applied as ``RLIMIT_AS`` and ``RLIMIT_CPU`` where the
    host supports them. ``cgroup_path`` names a per-build cgroup v2 directory
    the driver joins before ``exec``; it is ``None`` when the backend could not
    create one.
    """

    max_memory_bytes: int
    max_cpu_seconds: int
    run_as_uid: int | None = None
    run_as_gid: int | None = None
    launcher: tuple[str, ...] = ()
    cgroup_path: Path | None = None


@dataclass(frozen=True)
class CompilerRun:
    exit_code: int
    diagnostics: tuple[RawDiagnostic, ...]
    timed_out: bool = False
    cancelled: bool = False


@dataclass(frozen=True)
class ModuleCompilation:
    """What compiling a plan's modules produced before budget truncation.

    ``timed_out_file`` names the module that was running (or was next to run)
    when the build's wall clock expired; the caller replaces the partial
    diagnostics with the single timeout diagnostic, as it always has.
    ``cancelled`` means the build was stopped from the outside and has no
    result to report.
    """

    diagnostics: tuple[Diagnostic, ...]
    timed_out_file: str | None = None
    cancelled: bool = False


@dataclass(frozen=True)
class BuildResult:
    build_id: str
    environment_id: str
    ok: bool
    sorry_count: int
    diagnostics: tuple[Diagnostic, ...]
    dropped: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": "done",
            "build_id": self.build_id,
            "environment_id": self.environment_id,
            "ok": self.ok,
            "sorry_count": self.sorry_count,
            "diagnostics": [diagnostic.to_dict() for diagnostic in self.diagnostics],
            "dropped": self.dropped,
        }


class BuildState(StrEnum):
    """Where a build is in its lifecycle."""

    RUNNING = "running"
    DONE = "done"
    CANCELLED = "cancelled"
    ERROR = "error"


@dataclass(frozen=True)
class BuildRecord:
    """A build's persisted state, readable from any replica.

    ``result`` holds the wire ``done`` payload once the build finished; it is
    ``None`` while running and for cancelled builds. ``error`` carries the
    failure text when the build died of an internal fault instead of producing
    a compile result. The record is an internal shape: only the wire shapes
    ``running`` / ``done`` / the ``build_cancelled`` and ``build_not_found``
    errors are contractual.
    """

    build_id: str
    state: BuildState
    result: dict[str, Any] | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "build_id": self.build_id,
            "state": self.state.value,
            "result": self.result,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "BuildRecord":
        return cls(
            build_id=str(payload["build_id"]),
            state=BuildState(str(payload["state"])),
            result=payload.get("result"),
            error=payload.get("error"),
        )


class BuildCancellation:
    """A cooperative cancel signal shared by the caller and the worker thread.

    Threads poll ``is_cancelled`` at their own checkpoints: the slot queue, the
    boundary between modules, and the compiler driver's wait loop. Setting the
    event is all a cancel needs; the worker owns the cleanup.
    """

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    def is_cancelled(self) -> bool:
        return self._event.is_set()


class BuildCancelled(Exception):
    """Raised inside the worker when a build is stopped before it settles."""
