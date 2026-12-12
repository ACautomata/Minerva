import time
from datetime import timedelta
from pathlib import Path

from minerva.application.environment.model import (
    Environment,
    EnvironmentManifest,
    EnvironmentUnavailable,
    LeanPackage,
)
from minerva.application.environment.repository import (
    EnvironmentProbe,
    OleanEnvironmentStore,
)


class ResolveEnvironment:
    """Resolve the one fixed environment this process serves.

    The manifest declares the packages and the module roots each provides; the
    toolchain itself is a package named by the manifest whose version is probed
    from the installed binary. Both are folded into ``environment_id``.

    Resolution verifies every declared module root against what the toolchain
    actually installs and raises :class:`EnvironmentUnavailable` otherwise, so a
    deployment fails at startup instead of serving an incomplete environment.
    """

    def __init__(self, probe: EnvironmentProbe, manifest: EnvironmentManifest) -> None:
        self._probe = probe
        self._manifest = manifest
        self._current: Environment | None = None

    def current(self) -> Environment:
        if self._current is None:
            lean_version = self._probe.lean_version()
            olean_directory = self._probe.olean_directory()
            packages = self._packages(lean_version)
            self._require_installed(olean_directory, packages)
            self._current = Environment.from_packages(
                lean_version, olean_directory, packages
            )
        return self._current

    def _packages(self, lean_version: str) -> tuple[LeanPackage, ...]:
        toolchain = LeanPackage(
            name=self._manifest.toolchain_name,
            version=lean_version,
            module_roots=self._manifest.toolchain_module_roots,
        )
        return (toolchain, *self._manifest.packages)

    def _require_installed(
        self, olean_directory: Path, packages: tuple[LeanPackage, ...]
    ) -> None:
        installed = self._probe.available_module_roots()
        missing = [
            f"{package.name!r} provides {root!r}"
            for package in packages
            for root in package.module_roots
            if root not in installed
        ]
        if missing:
            raise EnvironmentUnavailable(
                "the declared environment is missing module roots under "
                f"{olean_directory}: " + ", ".join(missing)
            )


class ReclaimStaleEnvironments:
    """Delete cached olean trees of environments this process no longer serves.

    The process serves exactly one environment, but the shared cache keeps the
    trees of every environment that ran here before (and on other replicas).
    A tree is reclaimed once its newest modification is older than the
    retention period, so an upgrade leaves the old environment's cache intact
    for a grace window and then frees the space.

    The served environment is never reclaimed, and running the reclamation repeatedly
    is a no-op once stale trees are gone.
    """

    def __init__(self, store: OleanEnvironmentStore, retention: timedelta) -> None:
        self._store = store
        self._retention = retention

    def reclaim(
        self, environment_id: str, now: float | None = None
    ) -> tuple[str, ...]:
        cutoff = (time.time() if now is None else now) - self._retention.total_seconds()
        reclaimed: list[str] = []
        for known in self._store.environment_ids():
            if known == environment_id:
                continue
            newest = self._store.newest_modification(known)
            if newest is not None and newest >= cutoff:
                continue
            self._store.remove_environment(known)
            reclaimed.append(known)
        return tuple(reclaimed)
