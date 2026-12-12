import os
import sys
from dataclasses import dataclass
from pathlib import Path

from minerva.application.environment.model import Limits

DEFAULT_TOKEN = "dev-token"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
DEFAULT_SANDBOX_BACKEND = "auto"
DEFAULT_ENVIRONMENT_MANIFEST = (
    Path(__file__).resolve().parent
    / "application"
    / "environment"
    / "preset-packages.json"
)
DEFAULT_ENVIRONMENT_RETENTION_DAYS = 7


@dataclass(frozen=True)
class Settings:
    """Runtime configuration.

    The bearer token comes from ``MINERVA_TOKEN``. The documented development
    default is ``dev-token``; deployments must set the variable.

    ``MINERVA_MAX_BUILD_SECONDS`` lowers the per-build wall clock (tests use a
    small value); ``MINERVA_MAX_CONCURRENT_BUILDS`` caps concurrency and
    ``MINERVA_SANDBOX_BACKEND`` selects ``auto``, ``linux`` or ``portable``.
    ``MINERVA_MAX_FILES``, ``MINERVA_MAX_SOURCE_BYTES`` and
    ``MINERVA_MAX_COMPRESSION_RATIO`` tune the snapshot-archive limits; the
    ratio is the decompressed-to-compressed guard against transfer bombs.

    ``MINERVA_ENVIRONMENT_MANIFEST`` points at the preset package manifest that
    declares the served packages and their module roots; the checked-in default
    describes the bare Lean toolchain. A production image points it at a
    manifest that also declares Mathlib. ``MINERVA_ENVIRONMENT_RETENTION_DAYS``
    (default 7) is how long oleans of environments this process no longer serves
    stay in the shared cache before startup reclamation removes them.
    """

    token: str = DEFAULT_TOKEN
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    lean_bin: str = "lean"
    limits: Limits = Limits()
    max_concurrent_builds: int | None = None
    sandbox_backend: str = DEFAULT_SANDBOX_BACKEND
    cache_dir: Path = Path.home() / ".cache" / "minerva"
    environment_manifest: Path = DEFAULT_ENVIRONMENT_MANIFEST
    environment_retention_days: int = DEFAULT_ENVIRONMENT_RETENTION_DAYS

    @classmethod
    def default_cache_dir(cls) -> Path:
        """The shared build cache lives under the user cache directory.

        ``MINERVA_CACHE_DIR`` overrides it outright; otherwise XDG on Linux and
        ``~/Library/Caches`` on macOS follow the platform convention.
        """
        configured = os.environ.get("MINERVA_CACHE_DIR")
        if configured:
            return Path(configured)
        xdg_cache = os.environ.get("XDG_CACHE_HOME")
        if xdg_cache:
            return Path(xdg_cache) / "minerva"
        if sys.platform == "darwin":
            return Path.home() / "Library" / "Caches" / "minerva"
        return Path.home() / ".cache" / "minerva"

    @classmethod
    def from_environment(cls) -> "Settings":
        defaults = Limits()
        concurrency = os.environ.get("MINERVA_MAX_CONCURRENT_BUILDS")
        return cls(
            token=os.environ.get("MINERVA_TOKEN", DEFAULT_TOKEN),
            host=os.environ.get("MINERVA_HOST", DEFAULT_HOST),
            port=int(os.environ.get("MINERVA_PORT", str(DEFAULT_PORT))),
            lean_bin=os.environ.get("MINERVA_LEAN_BIN", "lean"),
            limits=Limits(
                max_files=int(
                    os.environ.get("MINERVA_MAX_FILES", str(defaults.max_files))
                ),
                max_source_bytes=int(
                    os.environ.get(
                        "MINERVA_MAX_SOURCE_BYTES", str(defaults.max_source_bytes)
                    )
                ),
                max_compression_ratio=int(
                    os.environ.get(
                        "MINERVA_MAX_COMPRESSION_RATIO",
                        str(defaults.max_compression_ratio),
                    )
                ),
                max_build_seconds=int(
                    os.environ.get("MINERVA_MAX_BUILD_SECONDS", str(defaults.max_build_seconds))
                ),
                max_build_memory_bytes=int(
                    os.environ.get(
                        "MINERVA_MAX_BUILD_MEMORY_BYTES",
                        str(defaults.max_build_memory_bytes),
                    )
                ),
            ),
            max_concurrent_builds=int(concurrency) if concurrency else None,
            sandbox_backend=os.environ.get(
                "MINERVA_SANDBOX_BACKEND", DEFAULT_SANDBOX_BACKEND
            ),
            cache_dir=cls.default_cache_dir(),
            environment_manifest=Path(
                os.environ.get(
                    "MINERVA_ENVIRONMENT_MANIFEST",
                    str(DEFAULT_ENVIRONMENT_MANIFEST),
                )
            ),
            environment_retention_days=int(
                os.environ.get(
                    "MINERVA_ENVIRONMENT_RETENTION_DAYS",
                    str(DEFAULT_ENVIRONMENT_RETENTION_DAYS),
                )
            ),
        )
