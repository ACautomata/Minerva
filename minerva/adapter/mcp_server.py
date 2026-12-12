from typing import Any

from mcp.server import MCPServer

from minerva.adapter.auth import BearerAuthMiddleware, MCPTransportMiddleware
from minerva.adapter.lean_compiler import LeanToolchain
from minerva.application.environment.model import Limits
from minerva.application.environment.repository import EnvironmentRepository
from minerva.application.environment.use_case import ResolveEnvironment
from minerva.config import Settings


class MinervaTools:
    """MCP tool surface. Each method is registered by reference on the server."""

    def __init__(self, environment: EnvironmentRepository, limits: Limits) -> None:
        self._environment = environment
        self._limits = limits

    def environment(self) -> dict[str, Any]:
        environment = self._environment.current()
        return {
            "environment_id": environment.environment_id,
            "lean_version": environment.lean_version,
            "packages": [package.to_dict() for package in environment.packages],
            "limits": self._limits.to_dict(),
        }


class MinervaServer:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        environment = ResolveEnvironment(LeanToolchain(settings.lean_bin))
        tools = MinervaTools(environment, settings.limits)
        self._mcp = MCPServer(
            "minerva",
            version="0.1.0",
            description="Stateless Lean 4 compile service",
        )
        self._mcp.add_tool(
            tools.environment,
            name="environment",
            description="Return the fixed Lean environment and its limits.",
        )

    def asgi_app(self):
        mcp_app = self._mcp.streamable_http_app(
            streamable_http_path="/mcp",
            stateless_http=True,
            json_response=True,
            max_request_body_size=self._settings.limits.max_call_bytes,
        )
        transport_app = MCPTransportMiddleware(mcp_app, path="/mcp")
        return BearerAuthMiddleware(transport_app, self._settings.token)
