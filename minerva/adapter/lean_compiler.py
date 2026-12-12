import re
import subprocess
from pathlib import Path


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
