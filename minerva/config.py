import os
from dataclasses import dataclass

from minerva.application.environment.model import Limits

DEFAULT_TOKEN = "dev-token"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000


@dataclass(frozen=True)
class Settings:
    """Runtime configuration.

    The bearer token comes from ``MINERVA_TOKEN``. The documented development
    default is ``dev-token``; deployments must set the variable.
    """

    token: str = DEFAULT_TOKEN
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    lean_bin: str = "lean"
    limits: Limits = Limits()

    @classmethod
    def from_environment(cls) -> "Settings":
        return cls(
            token=os.environ.get("MINERVA_TOKEN", DEFAULT_TOKEN),
            host=os.environ.get("MINERVA_HOST", DEFAULT_HOST),
            port=int(os.environ.get("MINERVA_PORT", str(DEFAULT_PORT))),
            lean_bin=os.environ.get("MINERVA_LEAN_BIN", "lean"),
        )
