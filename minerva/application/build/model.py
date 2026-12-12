import json
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

MAX_DIAGNOSTICS = 200
MAX_DIAGNOSTIC_BYTES = 64 * 1024
TIMEOUT_MESSAGE_PREFIX = "timeout: build exceeded"


@dataclass(frozen=True)
class SandboxCapabilities:
    """Isolation guarantees a sandbox backend can actually enforce."""

    network_isolation: bool
    unprivileged_uid: bool


@dataclass(frozen=True)
class SandboxPolicy:
    """How a compiler process is confined inside one build workspace.

    The policy is data only; the compiler driver interprets it. ``launcher`` is
    an executable prefix (for example ``bwrap --unshare-net ...``) prepended to
    every compiler command; it already carries the workspace paths. ``run_as_uid``
    and ``run_as_gid`` ask the driver to drop privileges before ``exec`` (used
    when the server itself runs as root). ``max_memory_bytes`` and
    ``max_cpu_seconds`` are applied as ``RLIMIT_AS`` and ``RLIMIT_CPU`` where the
    host supports them.
    """

    max_memory_bytes: int
    max_cpu_seconds: int
    run_as_uid: int | None = None
    run_as_gid: int | None = None
    launcher: tuple[str, ...] = ()


@dataclass(frozen=True)
class RawDiagnostic:
    """A diagnostic exactly as ``lean --json`` reports it: 1-based lines, 0-based columns."""

    line: int
    column: int
    end_line: int
    end_column: int
    severity: str
    message: str


@dataclass(frozen=True)
class CompilerRun:
    exit_code: int
    diagnostics: tuple[RawDiagnostic, ...]
    timed_out: bool = False
    cancelled: bool = False


@dataclass(frozen=True)
class Diagnostic:
    file: str
    line: int
    column: int
    end_line: int
    end_column: int
    severity: str
    message: str

    @classmethod
    def from_lean(cls, raw: RawDiagnostic, file: str) -> "Diagnostic":
        return cls(
            file=file,
            line=raw.line,
            column=raw.column + 1,
            end_line=raw.end_line,
            end_column=raw.end_column + 1,
            severity=raw.severity,
            message=raw.message,
        )

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "Diagnostic":
        """Rebuild a diagnostic persisted next to a cached olean."""
        return cls(
            file=str(payload["file"]),
            line=int(payload["line"]),
            column=int(payload["column"]),
            end_line=int(payload["endLine"]),
            end_column=int(payload["endColumn"]),
            severity=str(payload["severity"]),
            message=str(payload["message"]),
        )

    @classmethod
    def timeout(cls, file: str, seconds: int) -> "Diagnostic":
        """The single diagnostic a timed-out build returns.

        It keeps Lean's ``error`` severity so that ``ok`` stays false for every
        client that only branches on severity. The message starts with the
        stable marker ``timeout: build exceeded <N>s`` so clients can recognise
        it without parsing free text; the file is the module that was running
        when the deadline expired (empty when no module had started).
        """
        return cls(
            file=file,
            line=1,
            column=1,
            end_line=1,
            end_column=1,
            severity="error",
            message=f"{TIMEOUT_MESSAGE_PREFIX} {seconds}s",
        )

    def is_error(self) -> bool:
        return self.severity == "error"

    def is_sorry(self) -> bool:
        normalized = self.message.replace("`", "").replace("'", "")
        return "declaration uses sorry" in normalized

    def to_dict(self) -> dict[str, Any]:
        return {
            "file": self.file,
            "line": self.line,
            "column": self.column,
            "endLine": self.end_line,
            "endColumn": self.end_column,
            "severity": self.severity,
            "message": self.message,
        }


class DiagnosticBudget:
    """Caps returned diagnostics by count and serialized size, reporting the rest as dropped."""

    def __init__(self, max_items: int = MAX_DIAGNOSTICS, max_bytes: int = MAX_DIAGNOSTIC_BYTES) -> None:
        self._max_items = max_items
        self._max_bytes = max_bytes

    def apply(self, diagnostics: list[Diagnostic]) -> tuple[tuple[Diagnostic, ...], int]:
        kept: list[Diagnostic] = []
        used_bytes = 0
        for diagnostic in diagnostics:
            encoded = json.dumps(diagnostic.to_dict(), ensure_ascii=False).encode("utf-8")
            if len(kept) >= self._max_items or used_bytes + len(encoded) > self._max_bytes:
                break
            kept.append(diagnostic)
            used_bytes += len(encoded)
        return tuple(kept), len(diagnostics) - len(kept)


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


class BuildError(Exception):
    """A rejected build operation, carrying a stable protocol error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    def to_dict(self) -> dict[str, str]:
        return {"status": "error", "code": self.code, "message": self.message}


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
