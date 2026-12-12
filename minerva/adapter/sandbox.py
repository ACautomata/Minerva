import os
import pwd
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path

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
    (macOS rejects it with EINVAL). It does **not** isolate the network and
    cannot drop root: use the Linux backend for those.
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
    """Linux backend: network namespace, optional uid drop, rlimits.

    Selection prefers bubblewrap, then util-linux ``unshare``:

    * ``bwrap --unshare-net`` gives an empty network namespace, a read-only
      view of the host, and a writable bind of the build directory. When the
      server runs as root the same invocation unshares a user namespace and
      runs as the ``nobody`` uid/gid.
    * ``unshare --net`` gives network isolation only. When the server runs as
      root it is combined with ``setpriv`` so the compiler still runs as
      ``nobody``; without ``setpriv`` this backend falls back to a plain
      process with dropped privileges and **no** network isolation, which is
      reported through :class:`SandboxCapabilities` so tests and operators can
      see the weaker guarantee.
    * Without either tool the compiler still runs in its own process group,
      with rlimits and (when root) as ``nobody``.

    Every mode applies ``RLIMIT_AS`` and ``RLIMIT_CPU`` in ``preexec_fn``.
    """

    def __init__(
        self,
        capabilities: SandboxCapabilities,
        launcher: tuple[str, ...],
        owner: tuple[int, int] | None,
        run_as: tuple[int, int] | None,
        binds_workspace: bool,
    ) -> None:
        self.capabilities = capabilities
        self._launcher = launcher
        self._owner = owner
        self._run_as = run_as
        self._binds_workspace = binds_workspace

    @classmethod
    def detect(cls) -> "LinuxSandbox | None":
        if sys.platform != "linux":
            return None
        euid = os.geteuid()
        nobody = cls._nobody_identity() if euid == 0 else None

        bwrap = shutil.which("bwrap")
        if bwrap and cls._probe(
            [bwrap, "--unshare-net", "--die-with-parent", "--ro-bind", "/", "/", "/bin/true"]
        ):
            if euid != 0:
                return cls(
                    SandboxCapabilities(True, True),
                    (bwrap, "--unshare-net", "--die-with-parent", "--ro-bind", "/", "/"),
                    None,
                    None,
                    True,
                )
            if nobody and cls._probe(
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
                    "/bin/true",
                ]
            ):
                return cls(
                    SandboxCapabilities(True, True),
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
                    ),
                    nobody,
                    None,
                    True,
                )

        unshare = shutil.which("unshare")
        if unshare and cls._probe([unshare, "--net", "--", "/bin/true"]):
            if euid != 0:
                return cls(
                    SandboxCapabilities(True, True),
                    (unshare, "--net", "--"),
                    None,
                    None,
                    False,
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
                    SandboxCapabilities(True, True),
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
                )

        return cls(
            SandboxCapabilities(False, euid != 0 or nobody is not None),
            (),
            nobody,
            nobody,
            False,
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
            policy = SandboxPolicy(
                max_memory_bytes=limits.max_build_memory_bytes,
                max_cpu_seconds=limits.max_build_seconds,
                run_as_uid=self._run_as[0] if self._run_as else None,
                run_as_gid=self._run_as[1] if self._run_as else None,
                launcher=launcher,
            )
            yield SandboxWorkspace(tree.root, policy)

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
