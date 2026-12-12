import json
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path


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
    name: str
    version: str

    def to_dict(self) -> dict[str, str]:
        return {"name": self.name, "version": self.version}


@dataclass(frozen=True)
class Environment:
    environment_id: str
    lean_version: str
    packages: tuple[LeanPackage, ...]
    olean_directory: Path
    modules: frozenset[str]

    @classmethod
    def from_toolchain(
        cls,
        lean_version: str,
        olean_directory: Path,
        modules: frozenset[str],
        packages: tuple[LeanPackage, ...],
    ) -> "Environment":
        manifest = {
            "lean_version": lean_version,
            "packages": [package.to_dict() for package in packages],
        }
        canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":"))
        environment_id = sha256(canonical.encode("utf-8")).hexdigest()
        return cls(
            environment_id=environment_id,
            lean_version=lean_version,
            packages=packages,
            olean_directory=olean_directory,
            modules=modules,
        )
