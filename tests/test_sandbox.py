import asyncio
import os
import socket
import time
from pathlib import Path

import pytest

from minerva.adapter.sandbox import SandboxFactory
from minerva.config import Settings

SOURCE = "def x := 1\n"
CAPABILITIES = SandboxFactory.capabilities(Settings.from_environment())


def compile_snapshot(path="Main.lean", content=SOURCE):
    return {"snapshot": {"files": [{"path": path, "content": content}]}}


def process_is_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def wait_until_gone(pid, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not process_is_alive(pid):
            return True
        time.sleep(0.02)
    return False


async def test_build_exceeding_the_wall_clock_returns_one_timeout_diagnostic(
    start_server, fake_toolchain, monkeypatch
):
    monkeypatch.setenv("MINERVA_MAX_BUILD_SECONDS", "1")
    fake_toolchain.write_script(
        responses={"Main.lean": {"exit_code": 0, "diagnostics": [], "sleep_seconds": 5}}
    )
    server = start_server()

    started = time.monotonic()
    async with server.mcp_client() as session:
        result = await server.call_tool(session, "compile", compile_snapshot())
    elapsed = time.monotonic() - started

    assert result["status"] == "done"
    assert result["ok"] is False
    assert result["sorry_count"] == 0
    assert result["dropped"] == 0
    assert len(result["diagnostics"]) == 1
    diagnostic = result["diagnostics"][0]
    assert diagnostic["severity"] == "error"
    assert diagnostic["message"].startswith("timeout: build exceeded 1s")
    assert diagnostic["file"] == "Main.lean"
    assert elapsed < 4.0


async def test_timeout_kills_the_whole_process_group_and_removes_the_workspace(
    start_server, fake_toolchain, monkeypatch
):
    monkeypatch.setenv("MINERVA_MAX_BUILD_SECONDS", "1")
    fake_toolchain.write_script(
        responses={
            "Main.lean": {
                "exit_code": 0,
                "diagnostics": [],
                "sleep_seconds": 5,
                "spawn_child": True,
            }
        }
    )
    server = start_server()

    async with server.mcp_client() as session:
        result = await server.call_tool(session, "compile", compile_snapshot())

    assert result["ok"] is False
    call = fake_toolchain.calls()[0]
    assert call["pgid"] == call["pid"], "the compiler must lead its own process group"
    assert wait_until_gone(call["pid"]), "the compiler process must not survive the timeout"
    assert call["child_pid"], "the fake compiler should have spawned a child"
    assert wait_until_gone(call["child_pid"]), "the whole process group must be killed"
    assert not Path(call["cwd"]).exists(), "the temporary workspace must be destroyed"


async def test_workspace_is_removed_after_a_successful_build(server, fake_toolchain):
    fake_toolchain.write_script(responses={"Main.lean": {"exit_code": 0, "diagnostics": []}})

    async with server.mcp_client() as session:
        result = await server.call_tool(session, "compile", compile_snapshot())

    assert result["ok"] is True
    cwd = fake_toolchain.calls()[0]["cwd"]
    assert not Path(cwd).exists()


async def test_workspace_is_removed_after_a_failed_build(server, fake_toolchain):
    fake_toolchain.write_script(
        responses={
            "Main.lean": {
                "exit_code": 1,
                "diagnostics": [{"severity": "error", "data": "unknown identifier"}],
            }
        }
    )

    async with server.mcp_client() as session:
        result = await server.call_tool(session, "compile", compile_snapshot())

    assert result["ok"] is False
    cwd = fake_toolchain.calls()[0]["cwd"]
    assert not Path(cwd).exists()


async def test_builds_beyond_the_concurrency_limit_wait_instead_of_failing(
    start_server, fake_toolchain, monkeypatch
):
    monkeypatch.setenv("MINERVA_MAX_CONCURRENT_BUILDS", "1")
    fake_toolchain.write_script(
        responses={
            "First.lean": {"exit_code": 0, "diagnostics": [], "sleep_seconds": 0.4},
            "Second.lean": {"exit_code": 0, "diagnostics": [], "sleep_seconds": 0.4},
        }
    )
    server = start_server()

    async def build(path):
        async with server.mcp_client() as session:
            return await server.call_tool(session, "compile", compile_snapshot(path))

    started = time.monotonic()
    first, second = await asyncio.gather(build("First.lean"), build("Second.lean"))
    elapsed = time.monotonic() - started

    assert first["status"] == "done" and first["ok"] is True
    assert second["status"] == "done" and second["ok"] is True
    calls = sorted(fake_toolchain.calls(), key=lambda call: call["started_at"])
    assert len(calls) == 2
    assert calls[1]["started_at"] - calls[0]["started_at"] >= 0.35
    assert elapsed >= 0.7


async def test_a_queued_build_still_obeys_the_wall_clock_limit(
    start_server, fake_toolchain, monkeypatch
):
    monkeypatch.setenv("MINERVA_MAX_CONCURRENT_BUILDS", "1")
    monkeypatch.setenv("MINERVA_MAX_BUILD_SECONDS", "1")
    fake_toolchain.write_script(
        responses={
            "First.lean": {"exit_code": 0, "diagnostics": [], "sleep_seconds": 5},
            "Second.lean": {"exit_code": 0, "diagnostics": [], "sleep_seconds": 5},
        }
    )
    server = start_server()

    async def build(path):
        async with server.mcp_client() as session:
            return await server.call_tool(session, "compile", compile_snapshot(path))

    started = time.monotonic()
    first, second = await asyncio.gather(build("First.lean"), build("Second.lean"))
    elapsed = time.monotonic() - started

    for result in (first, second):
        assert result["status"] == "done"
        assert result["ok"] is False
        assert len(result["diagnostics"]) == 1
        assert result["diagnostics"][0]["message"].startswith("timeout: build exceeded 1s")
    assert elapsed < 4.0


async def test_ok_and_sorry_count_are_computed_over_all_diagnostics_before_truncation(
    server, fake_toolchain
):
    diagnostics = [{"severity": "warning", "data": f"note {index}"} for index in range(200)]
    diagnostics += [{"severity": "warning", "data": "declaration uses `sorry`"} for _ in range(10)]
    diagnostics += [{"severity": "error", "data": f"error {index}"} for index in range(5)]
    fake_toolchain.write_script(
        responses={"Main.lean": {"exit_code": 1, "diagnostics": diagnostics}}
    )

    async with server.mcp_client() as session:
        result = await server.call_tool(session, "compile", compile_snapshot())

    assert len(result["diagnostics"]) == 200
    assert result["dropped"] == 15
    assert result["sorry_count"] == 10
    assert result["ok"] is False


async def test_many_diagnostics_are_truncated_with_an_exact_dropped_count(
    server, fake_toolchain
):
    diagnostics = [{"severity": "warning", "data": f"note {index}"} for index in range(450)]
    fake_toolchain.write_script(
        responses={"Main.lean": {"exit_code": 0, "diagnostics": diagnostics}}
    )

    async with server.mcp_client() as session:
        result = await server.call_tool(session, "compile", compile_snapshot())

    assert len(result["diagnostics"]) == 200
    assert result["dropped"] == 250
    assert result["ok"] is True


@pytest.mark.skipif(
    not CAPABILITIES.network_isolation,
    reason="the active sandbox backend cannot isolate the network on this host",
)
async def test_build_processes_cannot_reach_the_network(
    start_server, fake_toolchain
):
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    host, port = listener.getsockname()
    try:
        fake_toolchain.write_script(
            responses={
                "Main.lean": {
                    "exit_code": 0,
                    "diagnostics": [],
                    "probe_network": {"host": host, "port": port},
                }
            }
        )
        server = start_server()
        async with server.mcp_client() as session:
            result = await server.call_tool(session, "compile", compile_snapshot())
    finally:
        listener.close()

    assert result["ok"] is True
    assert fake_toolchain.calls()[0]["network_connected"] is False


@pytest.mark.skipif(
    not CAPABILITIES.unprivileged_uid,
    reason="the active sandbox backend cannot run builds as a non-root user on this host",
)
async def test_build_processes_run_without_root_privileges(server, fake_toolchain):
    fake_toolchain.write_script(responses={"Main.lean": {"exit_code": 0, "diagnostics": []}})

    async with server.mcp_client() as session:
        result = await server.call_tool(session, "compile", compile_snapshot())

    assert result["ok"] is True
    assert fake_toolchain.calls()[0]["uid"] != 0


@pytest.mark.skipif(
    not CAPABILITIES.cgroup_limits,
    reason="the active sandbox backend has no writable cgroup v2 hierarchy on this host",
)
async def test_build_processes_run_inside_a_cgroup_with_the_advertised_limits(
    start_server, fake_toolchain, monkeypatch
):
    monkeypatch.setenv("MINERVA_MAX_BUILD_MEMORY_BYTES", "268435456")
    fake_toolchain.write_script()
    server = start_server()

    async with server.mcp_client() as session:
        result = await server.call_tool(session, "compile", compile_snapshot())

    assert result["ok"] is True
    cgroup = fake_toolchain.calls()[0]["cgroup"]
    assert cgroup is not None, "the compiler must run inside the per-build cgroup"
    assert "minerva" in cgroup["path"]
    assert cgroup["memory.max"] == "268435456"
    assert cgroup["cpu.max"] == "100000 100000"
    assert cgroup["pids.max"] == "512"
