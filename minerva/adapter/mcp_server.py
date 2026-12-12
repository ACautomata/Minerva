import json
from datetime import timedelta
from typing import Any

from mcp.server import MCPServer
from mcp.types import CallToolResult, TextContent
from starlette.types import ASGIApp

from minerva.adapter.archive import GzipBase64ArchiveReader
from minerva.adapter.atomic_file import AtomicFileWriter
from minerva.adapter.auth import BearerAuthMiddleware, MCPTransportMiddleware
from minerva.adapter.build_record_store import FileBuildRecordStore
from minerva.adapter.content_store import FileContentStore
from minerva.adapter.environment_manifest import EnvironmentManifestFile
from minerva.adapter.lean_compiler import LeanCompiler, LeanToolchain
from minerva.adapter.olean_store import FileOleanStore
from minerva.adapter.sandbox import SandboxFactory
from minerva.adapter.workspace_olean import WorkspaceOleanFiles
from minerva.application.build.repository import BuildService
from minerva.application.build.use_case import BuildLifecycle, CompileModules, CompileSnapshot
from minerva.application.cache.use_case import ModuleCache
from minerva.application.environment.model import Limits
from minerva.application.environment.repository import EnvironmentRepository
from minerva.application.environment.use_case import (
    ReclaimStaleEnvironments,
    ResolveEnvironment,
)
from minerva.application.error import DomainError
from minerva.application.graph.use_case import PlanBuild
from minerva.application.snapshot.use_case import SnapshotParser
from minerva.config import Settings


class MinervaTools:
    """MCP tool surface. Each method is registered by reference on the server."""

    def __init__(
        self,
        environment: EnvironmentRepository,
        build: BuildService,
        limits: Limits,
    ) -> None:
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
    ) -> CallToolResult:
        try:
            payload = self._build.compile(snapshot, roots, wait_ms)
        except DomainError as error:
            return self._tool_result(error.to_dict(), is_error=True)
        return self._tool_result(payload)

    def get_build(self, build_id: str) -> CallToolResult:
        try:
            payload = self._build.get(build_id)
        except DomainError as error:
            return self._tool_result(error.to_dict(), is_error=True)
        return self._tool_result(payload)

    def cancel_build(self, build_id: str) -> CallToolResult:
        return self._tool_result(self._build.cancel(build_id))

    def _tool_result(self, payload: dict[str, Any], is_error: bool = False) -> CallToolResult:
        # The SDK prefixes messages it wraps as ToolError (``Error executing tool
        # compile: ...``), which would break the JSON error contract clients parse.
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        return CallToolResult(content=[TextContent(type="text", text=text)], is_error=is_error)


class MinervaServer:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        environment = ResolveEnvironment(
            LeanToolchain(settings.lean_bin),
            EnvironmentManifestFile(settings.environment_manifest).load(),
        )
        # Resolve eagerly: a host that does not match the declared manifest must
        # fail at startup, not on the first client's environment() call.
        current_environment = environment.current()
        writer = AtomicFileWriter()
        oleans = FileOleanStore(settings.cache_dir, writer)
        ReclaimStaleEnvironments(
            oleans, timedelta(days=settings.environment_retention_days)
        ).reclaim(current_environment.environment_id)
        module_cache = ModuleCache(oleans)
        build = CompileSnapshot(
            sandbox=SandboxFactory.from_settings(settings),
            modules=CompileModules(
                LeanCompiler(settings.lean_bin), module_cache, WorkspaceOleanFiles()
            ),
            limits=settings.limits,
            snapshot=SnapshotParser(settings.limits),
            planner=PlanBuild(),
            content=FileContentStore(settings.cache_dir, writer),
            archive=GzipBase64ArchiveReader(settings.limits),
            max_concurrent_builds=settings.max_concurrent_builds,
        )
        tools = MinervaTools(
            environment,
            BuildLifecycle(
                build,
                environment,
                FileBuildRecordStore(settings.cache_dir, writer),
            ),
            settings.limits,
        )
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
                "Compile a snapshot of source files, submitted either as an inline "
                "manifest or as a gzip+base64 archive, in an isolated build and "
                "return structured diagnostics."
            ),
        )
        self._mcp.add_tool(
            tools.get_build,
            name="get_build",
            description="Return the status and, once finished, the result of a build.",
        )
        self._mcp.add_tool(
            tools.cancel_build,
            name="cancel_build",
            description="Stop a running or queued build. Unknown and finished builds report not_found.",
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
