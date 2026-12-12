import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from minerva.application.environment.model import Limits

CGROUP_ROOT = Path("/sys/fs/cgroup")
MINERVA_CGROUP = "minerva"
SUBTREE_CONTROLLERS = "+cpu +memory +pids"
# One core: 100 ms of CPU per 100 ms of wall clock, the spec's per-build share.
CPU_MAX = "100000 100000"
MAX_PIDS = 512


class CgroupV2:
    """CPU, memory and PID limits for one build in a cgroup v2 hierarchy.

    Detection requires the unified hierarchy at ``/sys/fs/cgroup`` and a
    ``minerva`` parent this process may create child groups under and write
    ``cpu.max`` / ``memory.max`` / ``pids.max`` into (for example through
    systemd delegation). The probe actually creates, limits and removes a
    throwaway group, so a reported capability means a real per-build group can
    be made.

    Each build gets its own group. The compiler driver joins the process to it
    before ``exec`` so every descendant inherits the limits. When detection
    fails, the sandbox reports ``cgroup_limits=False`` and the rlimits in the
    compiler driver (``RLIMIT_AS`` / ``RLIMIT_CPU``) remain the fallback.
    """

    def __init__(self, parent: Path) -> None:
        self._parent = parent

    @classmethod
    def detect(cls, root: Path = CGROUP_ROOT) -> "CgroupV2 | None":
        if not (root / "cgroup.controllers").is_file():
            return None
        parent = root / MINERVA_CGROUP
        try:
            parent.mkdir(exist_ok=True)
            (parent / "cgroup.subtree_control").write_text(SUBTREE_CONTROLLERS)
        except OSError:
            return None
        if not cls._probe(parent):
            return None
        return cls(parent)

    @classmethod
    def _probe(cls, parent: Path) -> bool:
        probe = parent / f".probe-{os.getpid()}"
        try:
            probe.mkdir()
        except OSError:
            return False
        try:
            for name, value in (
                ("cpu.max", CPU_MAX),
                ("memory.max", str(1024 * 1024)),
                ("pids.max", "8"),
            ):
                (probe / name).write_text(value)
        except OSError:
            return False
        finally:
            cls._discard_group(probe)
        return True

    @contextmanager
    def create(self, limits: Limits) -> Iterator[Path | None]:
        group = self._parent / f"build-{uuid.uuid4().hex}"
        try:
            group.mkdir()
            (group / "cpu.max").write_text(CPU_MAX)
            (group / "memory.max").write_text(str(limits.max_build_memory_bytes))
            (group / "pids.max").write_text(str(MAX_PIDS))
        except OSError:
            # A hierarchy that stopped accepting groups degrades to rlimits
            # rather than failing the build.
            self._discard_group(group)
            yield None
            return
        try:
            yield group
        finally:
            self._discard_group(group)

    @classmethod
    def _discard_group(cls, group: Path) -> None:
        try:
            (group / "cgroup.kill").write_text("1")
        except OSError:
            pass
        try:
            group.rmdir()
        except OSError:
            pass
