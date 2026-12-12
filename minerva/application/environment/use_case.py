from minerva.application.environment.model import Environment, LeanPackage
from minerva.application.environment.repository import EnvironmentProbe

BUNDLED_PACKAGE_NAME = "lean"


class ResolveEnvironment:
    """Resolve the one fixed environment this process serves.

    The preset manifest currently bundles the toolchain's Init/Std/Lean
    libraries as a single entry carrying the Lean version.
    """

    def __init__(self, probe: EnvironmentProbe) -> None:
        self._probe = probe
        self._current: Environment | None = None

    def current(self) -> Environment:
        if self._current is None:
            lean_version = self._probe.lean_version()
            packages = (LeanPackage(name=BUNDLED_PACKAGE_NAME, version=lean_version),)
            self._current = Environment.from_toolchain(
                lean_version=lean_version,
                olean_directory=self._probe.olean_directory(),
                modules=self._probe.modules(),
                packages=packages,
            )
        return self._current
