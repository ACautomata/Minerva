import json
import os
import re
import resource
import signal
import subprocess
import time
from pathlib import Path

from minerva.application.build.model import (
    BuildCancellation,
    CompilerRun,
    SandboxPolicy,
)
from minerva.application.build.repository import BuildWorkspace
from minerva.application.diagnostics.model import RawDiagnostic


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
            start_new_session=True,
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
            start_new_session=True,
        )
        return Path(completed.stdout.strip()) / "lib" / "lean"

    def available_module_roots(self) -> frozenset[str]:
        """Module roots the toolchain installs on this host.

        A top-level ``X.olean`` makes ``X`` importable, and a first-level
        directory ``X/`` makes every ``X.*`` module importable. The preset
        manifest is validated against this set; only the roots it declares are
        exposed as the environment's importable surface.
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
    """Drive ``lean --json`` per source file in a prepared workspace.

    Each invocation runs in its own process group (``start_new_session``) so a
    wall-clock timeout or a cancel can SIGKILL the compiler together with
    everything it spawned, leaving no orphans. The sandbox policy supplies the
    launcher (network namespace, uid), the memory/CPU rlimits, the privilege
    drop, and the per-build cgroup the child joins before ``exec``. The wait
    loop re-checks cancellation between short polls, so a cancel reaches the
    child promptly rather than at the next module boundary.

    ``lean --json`` only writes an olean when asked: without ``-o`` the module
    is checked but no artifact appears, so downstream ``import``s would fail
    and the shared cache would stay empty. The driver therefore names the
    module's own olean path inside the workspace, which is also where
    :class:`CompileModules` looks for it.
    """

    POLL_SECONDS = 0.05

    def __init__(self, lean_bin: str) -> None:
        self._lean_bin = lean_bin

    def compile(
        self,
        source_path: str,
        workspace: BuildWorkspace,
        olean_directory: Path,
        timeout_seconds: float,
        cancellation: BuildCancellation,
    ) -> CompilerRun:
        environment = dict(os.environ)
        # The workspace comes first so a module sees the oleans built (or
        # materialised from the cache) for its snapshot dependencies; the
        # fixed environment's oleans follow as the fallback.
        environment["LEAN_PATH"] = os.pathsep.join(
            (str(workspace.root), str(olean_directory))
        )
        command = [
            *workspace.policy.launcher,
            self._lean_bin,
            "--json",
            source_path,
            "-o",
            str(Path(source_path).with_suffix(".olean")),
        ]
        process = subprocess.Popen(
            command,
            cwd=workspace.root,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            start_new_session=True,
            preexec_fn=self._preexec(workspace.policy),
        )
        deadline = time.monotonic() + timeout_seconds
        while True:
            if cancellation.is_cancelled():
                self._kill_process_group(process)
                return CompilerRun(exit_code=-1, diagnostics=(), cancelled=True)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._kill_process_group(process)
                return CompilerRun(exit_code=-1, diagnostics=(), timed_out=True)
            try:
                stdout, _stderr = process.communicate(
                    timeout=min(remaining, self.POLL_SECONDS)
                )
            except subprocess.TimeoutExpired:
                continue
            break

        diagnostics = [
            diagnostic
            for line in stdout.splitlines()
            if line.strip()
            if (diagnostic := self._parse_diagnostic(line)) is not None
        ]
        return CompilerRun(exit_code=process.returncode, diagnostics=tuple(diagnostics))

    def _kill_process_group(self, process: subprocess.Popen) -> None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        process.communicate()

    def _preexec(self, policy: SandboxPolicy):
        def apply() -> None:
            if policy.cgroup_path is not None:
                # Join the per-build cgroup before exec (and before dropping
                # privileges) so the compiler and everything it spawns inherit
                # cpu.max / memory.max / pids.max.
                try:
                    (policy.cgroup_path / "cgroup.procs").write_text(str(os.getpid()))
                except OSError:
                    pass
            try:
                resource.setrlimit(
                    resource.RLIMIT_AS,
                    (policy.max_memory_bytes, policy.max_memory_bytes),
                )
            except (ValueError, OSError):
                # macOS rejects RLIMIT_AS; the Linux backend is where memory is enforced.
                pass
            try:
                resource.setrlimit(
                    resource.RLIMIT_CPU,
                    (policy.max_cpu_seconds, policy.max_cpu_seconds + 1),
                )
            except (ValueError, OSError):
                pass
            if policy.run_as_uid is not None and policy.run_as_gid is not None:
                os.setgroups([])
                os.setgid(policy.run_as_gid)
                os.setuid(policy.run_as_uid)

        return apply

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
