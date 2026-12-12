import json
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path


class EnvironmentUnavailable(RuntimeError):
    """The host's Lean installation does not match the declared preset manifest.

    Raised while resolving the served environment so a misconfigured deployment
    fails at startup instead of serving an environment that silently lacks a
    package the manifest promised.
    """


@dataclass(frozen=True)
class Limits:
    max_files: int = 2000
    max_source_bytes: int = 32 * 1024 * 1024
    max_call_bytes: int = 16 * 1024 * 1024
    max_build_seconds: int = 600
    max_build_memory_bytes: int = 4 * 1024 * 1024 * 1024
    # Decompressed bytes a snapshot archive may produce per compressed byte.
    # Not part of the public limits document: it is a transfer-bomb guard.
    max_compression_ratio: int = 100

    def to_dict(self) -> dict[str, int]:
        return {
            "max_files": self.max_files,
            "max_source_bytes": self.max_source_bytes,
            "max_call_bytes": self.max_call_bytes,
            "max_build_seconds": self.max_build_seconds,
        }


@dataclass(frozen=True)
class LeanPackage:
    """One package whose oleans the shared environment provides.

    ``module_roots`` are the top-level module names a client may import from
    this package (``Mathlib`` makes every ``Mathlib.*`` module importable).
    They participate in the environment identity but are not part of the
    ``environment()`` package document, which reports ``name`` and ``version``.
    """

    name: str
    version: str
    module_roots: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, str]:
        return {"name": self.name, "version": self.version}


@dataclass(frozen=True)
class EnvironmentManifest:
    """The declared composition of the environment: toolchain plus preset packages.

    The toolchain's version is not declared here -- the installed ``lean`` binary
    is probed for it -- so one manifest can describe a toolchain upgrade that
    keeps the same module layout. Every declared module root must exist on the
    host, which is what makes resolution fail loudly on a missing package.
    """

    toolchain_name: str
    toolchain_module_roots: tuple[str, ...]
    packages: tuple[LeanPackage, ...] = ()


@dataclass(frozen=True)
class Environment:
    environment_id: str
    lean_version: str
    packages: tuple[LeanPackage, ...]
    olean_directory: Path
    modules: frozenset[str]

    @classmethod
    def from_packages(
        cls,
        lean_version: str,
        olean_directory: Path,
        packages: tuple[LeanPackage, ...],
    ) -> "Environment":
        """Derive the identity from the toolchain version and the package manifest.

        Each package contributes its name, version and module roots, so changing
        the toolchain or any manifest entry yields a different ``environment_id``
        and therefore a fresh slice of the shared olean cache.
        """
        manifest = {
            "lean_version": lean_version,
            "packages": [
                {
                    "name": package.name,
                    "version": package.version,
                    "module_roots": sorted(package.module_roots),
                }
                for package in packages
            ],
        }
        canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":"))
        environment_id = sha256(canonical.encode("utf-8")).hexdigest()
        modules = frozenset(
            root for package in packages for root in package.module_roots
        )
        return cls(
            environment_id=environment_id,
            lean_version=lean_version,
            packages=packages,
            olean_directory=olean_directory,
            modules=modules,
        )
