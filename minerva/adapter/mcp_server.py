from typing import Any

from mcp.server import MCPServer
from starlette.types import ASGIApp

from minerva.adapter.auth import BearerAuthMiddleware, MCPTransportMiddleware
from minerva.adapter.lean_compiler import LeanCompiler, LeanToolchain
from minerva.adapter.sandbox import SandboxFactory
from minerva.application.build.use_case import CompileSnapshot
from minerva.application.environment.model import Limits
from minerva.application.environment.repository import EnvironmentRepository
from minerva.application.environment.use_case import ResolveEnvironment
from minerva.application.snapshot.model import Snapshot
from minerva.config import Settings


class MinervaTools:
    """MCP tool surface. Each method is registered by reference on the server."""

    def __init__(self, environment: EnvironmentRepository, build: CompileSnapshot, limits: Limits) -> None:
        self._environment = environment
        self._build = build
        self._limits = limits

    def environment(self) -> dict[str, Any]:
        environment = self._environment.current()
        return {
            "environment_id": environment.environment_id,
            "lean_version": environment.lean_version,
            "packages": [package.to_dict() for package in environment.packages],
            "limits": self._limits.to_dict(),
        }

    def compile(
        self,
        snapshot: dict[str, Any],
        roots: list[str] | None = None,
        wait_ms: int = 3000,
    ) -> dict[str, Any]:
        parsed = Snapshot.from_arguments(snapshot, roots)
        return self._build.execute(parsed).to_dict()


class MinervaServer:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        environment = ResolveEnvironment(LeanToolchain(settings.lean_bin))
        build = CompileSnapshot(
            environment=environment,
            sandbox=SandboxFactory.from_settings(settings),
            compiler=LeanCompiler(settings.lean_bin),
            limits=settings.limits,
            max_concurrent_builds=settings.max_concurrent_builds,
        )
        tools = MinervaTools(environment, build, settings.limits)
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
        self._mcp.add_tool(
            tools.compile,
            name="compile",
            description=(
                "Compile an inline snapshot of source files in an isolated build and "
                "return structured diagnostics."
            ),
        )

    def asgi_app(self) -> ASGIApp:
        mcp_app = self._mcp.streamable_http_app(
            streamable_http_path="/mcp",
            stateless_http=True,
            json_response=True,
            max_request_body_size=self._settings.limits.max_call_bytes,
        )
        return MCPTransportMiddleware(
            BearerAuthMiddleware(mcp_app, self._settings.token),
            path="/mcp",
        )
