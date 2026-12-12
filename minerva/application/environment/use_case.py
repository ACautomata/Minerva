from pathlib import Path

from minerva.application.environment.model import (
    Environment,
    EnvironmentManifest,
    EnvironmentUnavailable,
    LeanPackage,
)
from minerva.application.environment.repository import EnvironmentProbe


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
