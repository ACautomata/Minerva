import json
from dataclasses import dataclass
from typing import Any

MAX_DIAGNOSTICS = 200
MAX_DIAGNOSTIC_BYTES = 64 * 1024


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
