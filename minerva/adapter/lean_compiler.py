import json
import os
import re
import subprocess
from pathlib import Path

from minerva.application.build.model import CompilerRun, RawDiagnostic


class LeanToolchain:
    """Probes the Lean toolchain installed on this host."""

    def __init__(self, lean_bin: str) -> None:
        self._lean_bin = lean_bin

    def lean_version(self) -> str:
        completed = subprocess.run(
            [self._lean_bin, "--version"],
            capture_output=True,
            text=True,
            check=True,
        )
        match = re.search(r"version\s+([^,\s)]+)", completed.stdout)
        if match is None:
            raise RuntimeError(f"cannot parse Lean version from {completed.stdout!r}")
        return match.group(1)

    def olean_directory(self) -> Path:
        completed = subprocess.run(
            [self._lean_bin, "--print-prefix"],
            capture_output=True,
            text=True,
            check=True,
        )
        return Path(completed.stdout.strip()) / "lib" / "lean"

    def modules(self) -> frozenset[str]:
        """Module roots the fixed environment provides.

        A top-level ``X.olean`` makes ``X`` importable, and a first-level
        directory ``X/`` makes every ``X.*`` module importable.
        """
        directory = self.olean_directory()
        if not directory.is_dir():
            return frozenset()
        names: set[str] = set()
        for entry in directory.iterdir():
            if entry.is_dir():
                names.add(entry.name)
            elif entry.suffix == ".olean":
                names.add(entry.stem)
        return frozenset(names)


class LeanCompiler:
    """Drive ``lean --json`` per source file in a prepared workspace."""

    def __init__(self, lean_bin: str) -> None:
        self._lean_bin = lean_bin

    def compile(
        self,
        source_path: str,
        workspace_root: Path,
        olean_directory: Path,
    ) -> CompilerRun:
        environment = dict(os.environ)
        environment["LEAN_PATH"] = str(olean_directory)
        completed = subprocess.run(
            [self._lean_bin, "--json", source_path],
            cwd=workspace_root,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        diagnostics = [
            diagnostic
            for line in completed.stdout.splitlines()
            if line.strip()
            if (diagnostic := self._parse_diagnostic(line)) is not None
        ]
        return CompilerRun(exit_code=completed.returncode, diagnostics=tuple(diagnostics))

    def _parse_diagnostic(self, line: str) -> RawDiagnostic | None:
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            return None
        if not isinstance(payload, dict):
            return None
        position = payload.get("pos") or {}
        end = payload.get("endPos") or position
        return RawDiagnostic(
            line=int(position.get("line", 1)),
            column=int(position.get("column", 0)),
            end_line=int(end.get("line", position.get("line", 1))),
            end_column=int(end.get("column", position.get("column", 0))),
            severity=str(payload.get("severity", "error")),
            message=str(payload.get("data", "")),
        )
