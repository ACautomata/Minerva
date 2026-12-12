import os
import pwd
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path

from minerva.adapter.cgroup import CgroupV2
from minerva.application.build.model import SandboxCapabilities, SandboxPolicy
from minerva.application.build.repository import BuildSandbox, BuildWorkspace
from minerva.application.environment.model import Limits
from minerva.application.snapshot.model import SourceFile
from minerva.config import Settings


class SandboxWorkspace:
    def __init__(self, root: Path, policy: SandboxPolicy) -> None:
        self.root = root
        self.policy = policy


class TemporarySourceTree:
    """A fresh directory holding one snapshot, removed when the build ends.

    The directory is created outside the server's own tree (``tempfile``), the
    snapshot is written into it, and the whole tree is destroyed in ``__exit__``
    even when writing or compilation raises.
    """

    def __init__(self, files: Sequence[SourceFile]) -> None:
        self._files = files
        self._root: Path | None = None

    @property
    def root(self) -> Path:
        if self._root is None:
            raise RuntimeError("the source tree has not been prepared yet")
        return self._root

    def __enter__(self) -> "TemporarySourceTree":
        root = Path(tempfile.mkdtemp(prefix="minerva-build-")).resolve()
        self._root = root
        try:
            for source in self._files:
                destination = (root / source.path).resolve()
                if not destination.is_relative_to(root):
                    raise ValueError(f"source path {source.path!r} escapes the build sandbox")
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_text(source.content, encoding="utf-8")
        except BaseException:
            shutil.rmtree(root, ignore_errors=True)
            raise
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        if self._root is not None:
            shutil.rmtree(self._root, ignore_errors=True)

    def hand_ownership_to(self, uid: int, gid: int) -> None:
        """Hand the tree's ownership to the unprivileged user that runs the compiler."""
        try:
            os.chown(self.root, uid, gid)
            for path in self.root.rglob("*"):
                os.chown(path, uid, gid)
        except OSError:
            for path in [self.root, *self.root.rglob("*")]:
                os.chmod(path, 0o777 if path.is_dir() else 0o666)


class PortableSandbox:
    """Fallback backend for macOS and development hosts.

    Guarantees: a fresh temporary directory per build that is removed even when
    the build fails or is killed; every compiler runs in its own process group
    and that whole group is SIGKILLed at the wall-clock deadline; ``RLIMIT_CPU``
    is enforced and ``RLIMIT_AS`` is applied where the platform supports it
    (macOS rejects it with EINVAL).

    It does **not** isolate the network (``network_isolation=False``), cannot
    drop root (``unprivileged_uid=False`` when the server runs as root), leaves
    the rest of the filesystem readable and writable by the compiler
    (``read_only_environment=False``), and applies no cgroup limits
    (``cgroup_limits=False``). Those four flags are what
    :class:`SandboxCapabilities` reports.
    """

    capabilities = SandboxCapabilities(network_isolation=False, unprivileged_uid=False)

    def create(
        self,
        files: Sequence[SourceFile],
        limits: Limits,
    ) -> AbstractContextManager[BuildWorkspace]:
        return self._workspace(files, limits)

    @contextmanager
    def _workspace(self, files: Sequence[SourceFile], limits: Limits):
        with TemporarySourceTree(files) as tree:
            policy = SandboxPolicy(
                max_memory_bytes=limits.max_build_memory_bytes,
                max_cpu_seconds=limits.max_build_seconds,
            )
            yield SandboxWorkspace(tree.root, policy)


class LinuxSandbox:
    """Linux backend: network namespace, optional uid drop, cgroups, rlimits.

    Selection prefers bubblewrap, then util-linux ``unshare``. What each
    selected mode guarantees, and what it does not:

    * ``bwrap --unshare-net --ro-bind / /``: an empty network namespace, a
      read-only view of everything except the workspace, which is bound
      writable; when the server runs as root the same invocation unshares a
      user namespace and runs as ``nobody``.
      ``SandboxCapabilities(network_isolation=True, unprivileged_uid=True,
      read_only_environment=True, cgroup_limits=<probed>)``.
    * ``unshare --net`` (plus ``setpriv`` as ``nobody`` when root): network
      isolation and a non-root compiler, but the host filesystem stays
      readable and writable because no mount namespace is created.
      ``read_only_environment=False``.
    * No bwrap and no unshare: the compiler still runs in its own process
      group with rlimits and (when root) as ``nobody``, but with **no** network
      isolation and no read-only view.

    Every mode applies ``RLIMIT_AS`` and ``RLIMIT_CPU`` in ``preexec_fn``.
    When a writable cgroup v2 hierarchy is available (see :class:`CgroupV2`),
    each build also gets a per-build cgroup with ``cpu.max``, ``memory.max``
    and ``pids.max``; the compiler joins it before ``exec``. Without that
    hierarchy the cgroup capability is false and rlimits alone remain.
    """

    def __init__(
        self,
        capabilities: SandboxCapabilities,
        launcher: tuple[str, ...],
        owner: tuple[int, int] | None,
        run_as: tuple[int, int] | None,
        binds_workspace: bool,
        cgroups: CgroupV2 | None,
    ) -> None:
        self.capabilities = capabilities
        self._launcher = launcher
        self._owner = owner
        self._run_as = run_as
        self._binds_workspace = binds_workspace
        self._cgroups = cgroups

    @classmethod
    def detect(cls) -> "LinuxSandbox | None":
        if sys.platform != "linux":
            return None
        euid = os.geteuid()
        nobody = cls._nobody_identity() if euid == 0 else None
        cgroups = CgroupV2.detect()
        cgroup_limits = cgroups is not None

        bwrap = shutil.which("bwrap")
        # ``--dev`` must follow the read-only bind of ``/``: it replaces the
        # bind-mounted ``/dev`` with a fresh devtmpfs. Without it Lean cannot
        # open /dev/urandom inside the sandbox and aborts at startup.
        if bwrap and cls._probe(
            [
                bwrap,
                "--unshare-net",
                "--die-with-parent",
                "--ro-bind",
                "/",
                "/",
                "--dev",
                "/dev",
                "/bin/true",
            ]
        ):
            if euid != 0:
                return cls(
                    SandboxCapabilities(
                        network_isolation=True,
                        unprivileged_uid=True,
                        read_only_environment=True,
                        cgroup_limits=cgroup_limits,
                    ),
                    (
                        bwrap,
                        "--unshare-net",
                        "--die-with-parent",
                        "--ro-bind",
                        "/",
                        "/",
                        "--dev",
                        "/dev",
                    ),
                    None,
                    None,
                    True,
                    cgroups,
                )
            if (
                nobody
                and cls._probe_bwrap_workspace(bwrap, nobody)
                and cls._probe(
                    [
                        bwrap,
                        "--unshare-net",
                        "--unshare-user",
                        "--die-with-parent",
                        "--uid",
                        str(nobody[0]),
                        "--gid",
                        str(nobody[1]),
                        "--ro-bind",
                        "/",
                        "/",
                        "--dev",
                        "/dev",
                        "/bin/true",
                    ]
                )
            ):
                return cls(
                    SandboxCapabilities(
                        network_isolation=True,
                        unprivileged_uid=True,
                        read_only_environment=True,
                        cgroup_limits=cgroup_limits,
                    ),
                    (
                        bwrap,
                        "--unshare-net",
                        "--unshare-user",
                        "--die-with-parent",
                        "--uid",
                        str(nobody[0]),
                        "--gid",
                        str(nobody[1]),
                        "--ro-bind",
                        "/",
                        "/",
                        "--dev",
                        "/dev",
                    ),
                    nobody,
                    None,
                    True,
                    cgroups,
                )

        unshare = shutil.which("unshare")
        if unshare and cls._probe([unshare, "--net", "--", "/bin/true"]):
            if euid != 0:
                return cls(
                    SandboxCapabilities(
                        network_isolation=True,
                        unprivileged_uid=True,
                        cgroup_limits=cgroup_limits,
                    ),
                    (unshare, "--net", "--"),
                    None,
                    None,
                    False,
                    cgroups,
                )
            setpriv = shutil.which("setpriv")
            if nobody and setpriv and cls._probe(
                [
                    unshare,
                    "--net",
                    "--",
                    setpriv,
                    f"--reuid={nobody[0]}",
                    f"--regid={nobody[1]}",
                    "--clear-groups",
                    "--",
                    "/bin/true",
                ]
            ):
                return cls(
                    SandboxCapabilities(
                        network_isolation=True,
                        unprivileged_uid=True,
                        cgroup_limits=cgroup_limits,
                    ),
                    (
                        unshare,
                        "--net",
                        "--",
                        setpriv,
                        f"--reuid={nobody[0]}",
                        f"--regid={nobody[1]}",
                        "--clear-groups",
                        "--",
                    ),
                    nobody,
                    None,
                    False,
                    cgroups,
                )

        return cls(
            SandboxCapabilities(
                network_isolation=False,
                unprivileged_uid=euid != 0 or nobody is not None,
                cgroup_limits=cgroup_limits,
            ),
            (),
            nobody,
            nobody,
            False,
            cgroups,
        )

    def create(
        self,
        files: Sequence[SourceFile],
        limits: Limits,
    ) -> AbstractContextManager[BuildWorkspace]:
        return self._workspace(files, limits)

    @contextmanager
    def _workspace(self, files: Sequence[SourceFile], limits: Limits):
        with TemporarySourceTree(files) as tree:
            if self._owner is not None:
                tree.hand_ownership_to(*self._owner)
            launcher = self._launcher
            if self._binds_workspace:
                launcher = launcher + (
                    "--bind",
                    str(tree.root),
                    str(tree.root),
                    "--chdir",
                    str(tree.root),
                    "--",
                )
            with self._cgroup(limits) as cgroup_path:
                policy = SandboxPolicy(
                    max_memory_bytes=limits.max_build_memory_bytes,
                    max_cpu_seconds=limits.max_build_seconds,
                    run_as_uid=self._run_as[0] if self._run_as else None,
                    run_as_gid=self._run_as[1] if self._run_as else None,
                    launcher=launcher,
                    cgroup_path=cgroup_path,
                )
                yield SandboxWorkspace(tree.root, policy)

    @contextmanager
    def _cgroup(self, limits: Limits):
        if self._cgroups is None:
            yield None
            return
        with self._cgroups.create(limits) as group:
            yield group

    @classmethod
    def _nobody_identity(cls) -> tuple[int, int] | None:
        for name in ("nobody", "nfsnobody"):
            try:
                entry = pwd.getpwnam(name)
            except KeyError:
                continue
            return entry.pw_uid, entry.pw_gid
        return None

    @classmethod
    def _probe_bwrap_workspace(cls, bwrap: str, nobody: tuple[int, int]) -> bool:
        """Check that ``bwrap --uid`` can actually write the build workspace.

        Inside the user namespace ``--uid`` names, the uid is only meaningful
        when the namespace maps it; on hosts where it does not, the compiler
        runs as the overflow uid, cannot create its olean, and exits nonzero
        without a diagnostic. Probe a real workspace before committing to the
        bwrap mode so those hosts fall through to ``unshare`` + ``setpriv``.
        """
        with tempfile.TemporaryDirectory(prefix="minerva-bwrap-probe-") as root:
            try:
                os.chown(root, *nobody)
            except OSError:
                return False
            completed = subprocess.run(
                [
                    bwrap,
                    "--unshare-net",
                    "--unshare-user",
                    "--die-with-parent",
                    "--uid",
                    str(nobody[0]),
                    "--gid",
                    str(nobody[1]),
                    "--ro-bind",
                    "/",
                    "/",
                    "--dev",
                    "/dev",
                    "--bind",
                    root,
                    root,
                    "--chdir",
                    root,
                    "--",
                    "/bin/sh",
                    "-c",
                    "touch probe",
                ],
                capture_output=True,
                timeout=10,
            )
            return completed.returncode == 0 and (Path(root) / "probe").exists()

    @classmethod
    def _probe(cls, command: Sequence[str]) -> bool:
        try:
            completed = subprocess.run(command, capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return False
        return completed.returncode == 0


class SandboxFactory:
    """Pick the strongest backend the host can run, honouring an override."""

    @classmethod
    def from_settings(cls, settings: Settings) -> BuildSandbox:
        if settings.sandbox_backend == "portable":
            return PortableSandbox()
        linux = LinuxSandbox.detect()
        if settings.sandbox_backend == "linux":
            if linux is None:
                raise RuntimeError("the linux sandbox backend is not available on this host")
            return linux
        return linux or PortableSandbox()

    @classmethod
    def capabilities(cls, settings: Settings) -> SandboxCapabilities:
        try:
            return cls.from_settings(settings).capabilities
        except RuntimeError:
            return SandboxCapabilities(network_isolation=False, unprivileged_uid=False)
