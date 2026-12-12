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


SERVER_INSTRUCTIONS = """\
Minerva compiles Lean 4 snapshots against a fixed server-side environment: one Lean toolchain plus preset packages, identical for every request. Reach for it for per-file JSON diagnostics from that environment, or for Lean checks when no local toolchain is available.

The loop: `environment` reports the Lean version, importable packages, and limits. `compile` submits a snapshot and returns diagnostics, a running build id, or the paths whose content is missing. `get_build` polls a running build until it finishes. `cancel_build` stops a queued or running build.

Snapshots are stateless: a snapshot carries every local module the build imports, and the server caches compiled modules by content, so identical snapshots are cheap. A finished build reports `ok`, `sorry_count`, and `diagnostics`; failures arrive as isError results with a stable `code`. Tool descriptions give the exact arguments and result shapes."""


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
            instructions=SERVER_INSTRUCTIONS,
        )
        self._mcp.add_tool(
            tools.environment,
            name="environment",
            description=(
                "Return the fixed Lean 4 environment this server compiles in: "
                "lean_version, the preset packages whose modules you may import, "
                "request limits, and environment_id. Call it once before "
                "compiling to learn what a snapshot may import and whether it "
                "fits the limits."
            ),
        )
        self._mcp.add_tool(
            tools.compile,
            name="compile",
            description=(
                "Compile a Lean 4 snapshot in the server's fixed environment and "
                "return structured diagnostics. Submit one of snapshot.files "
                "({path, content} entries, or {path, sha256} for content already "
                "in the shared store) or snapshot.archive (gzip+base64 of that "
                "JSON array); include every local module the snapshot imports. "
                "roots is optional: module names or .lean paths, inferred from "
                "imports when omitted. compile waits up to wait_ms milliseconds "
                "(default 3000) and returns the finished result (status 'done' "
                "with ok, sorry_count, diagnostics, dropped), status 'running' "
                "with a build_id to poll via get_build, or status 'need_content' "
                "with the paths to resubmit with content."
            ),
        )
        self._mcp.add_tool(
            tools.get_build,
            name="get_build",
            description=(
                "Return the status and result of a build started by compile. "
                "Poll with its build_id until the status is no longer 'running': "
                "a finished build returns the same 'done' payload as compile. A "
                "cancelled build is an isError result with code build_cancelled; "
                "an unknown id is an isError result with code build_not_found."
            ),
        )
        self._mcp.add_tool(
            tools.cancel_build,
            name="cancel_build",
            description=(
                "Stop a queued or running build started by compile. Returns "
                "{'status': 'cancelled'} when this call stopped it, or "
                "{'status': 'not_found'} when the id is unknown, already "
                "finished, or already cancelled. A cancelled build keeps its "
                "record and has no result."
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
