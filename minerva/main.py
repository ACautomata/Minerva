import uvicorn

from minerva.adapter.mcp_server import MinervaServer
from minerva.config import Settings


def main() -> None:
    settings = Settings.from_environment()
    uvicorn.run(MinervaServer(settings).asgi_app(), host=settings.host, port=settings.port)
