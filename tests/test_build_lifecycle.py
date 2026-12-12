"""The asynchronous build lifecycle, observed through the MCP endpoint.

Every assertion here is external: the returned JSON and the fake compiler's
call log. A build's progress is read with ``get_build``; a cancellation is
observed as the compiler process dying and the record turning into
``build_cancelled``.
"""

import asyncio
import json
import os
import time

SOURCE = "import Std\n\ndef main : Nat := 41 + 1\n"


def snapshot(path="Main.lean", content=SOURCE):
    return {"snapshot": {"files": [{"path": path, "content": content}]}}


async def call(server, session, name, arguments):
    result = await session.call_tool(name, arguments)
    return result.is_error, json.loads(result.content[0].text)


async def wait_for_build(server, session, build_id, wanted, timeout=5.0):
    """Poll ``get_build`` until it reports one of the statuses in ``wanted``."""
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        is_error, last = await call(server, session, "get_build", {"build_id": build_id})
        if not is_error and last["status"] in wanted:
            return last
        await asyncio.sleep(0.02)
    raise AssertionError(f"build {build_id} never reached {wanted}: {last}")


def process_is_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def wait_until_gone(pid, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not process_is_alive(pid):
            return True
        await asyncio.sleep(0.02)
    return False


async def test_long_build_returns_running_then_get_build_returns_done(
    server, fake_toolchain
):
    fake_toolchain.write_script(
        responses={"Main.lean": {"exit_code": 0, "diagnostics": [], "sleep_seconds": 0.4}}
    )

    async with server.mcp_client() as session:
        started = time.monotonic()
        result = await server.call_tool(session, "compile", {**snapshot(), "wait_ms": 50})
        elapsed = time.monotonic() - started

        assert result["status"] == "running"
        assert result["build_id"]
        assert elapsed < 0.35, "compile must not wait for the whole build"
        build_id = result["build_id"]

        done = await wait_for_build(server, session, build_id, {"done"})

    assert done["status"] == "done"
    assert done["build_id"] == build_id
    assert done["ok"] is True
    assert done["diagnostics"] == []
    assert len(fake_toolchain.calls()) == 1


async def test_identical_inputs_keep_the_same_build_id(server, fake_toolchain):
    fake_toolchain.write_script()
    first_file = {"path": "A.lean", "content": "import Std\n\ndef a : Nat := 1\n"}
    second_file = {"path": "B.lean", "content": "import Std\n\ndef b : Nat := 2\n"}

    async with server.mcp_client() as session:
        first = await server.call_tool(
            session, "compile", {"snapshot": {"files": [first_file, second_file]}}
        )
        second = await server.call_tool(
            session, "compile", {"snapshot": {"files": [first_file, second_file]}}
        )
        reordered = await server.call_tool(
            session, "compile", {"snapshot": {"files": [second_file, first_file]}}
        )
        stored = await server.call_tool(
            session, "get_build", {"build_id": first["build_id"]}
        )

    assert first["status"] == "done"
    assert second["build_id"] == first["build_id"]
    assert reordered["build_id"] == first["build_id"], (
        "manifest order must not change the content-derived id"
    )
    assert stored == first


async def test_another_replica_reads_the_build_record(
    content_cache_dir, fake_toolchain, start_server
):
    fake_toolchain.write_script(
        responses={"Main.lean": {"exit_code": 0, "diagnostics": [], "sleep_seconds": 0.6}}
    )
    replica_a = start_server()
    replica_b = start_server()

    async with replica_a.mcp_client() as session_a:
        running = await replica_a.call_tool(
            session_a, "compile", {**snapshot(), "wait_ms": 0}
        )
    assert running["status"] == "running"
    build_id = running["build_id"]

    async with replica_b.mcp_client() as session_b:
        seen = await replica_b.call_tool(session_b, "get_build", {"build_id": build_id})
        assert seen == {"status": "running", "build_id": build_id}
        done = await wait_for_build(replica_b, session_b, build_id, {"done"})

    async with replica_a.mcp_client() as session_a:
        assert (
            await replica_a.call_tool(session_a, "get_build", {"build_id": build_id})
            == done
        )

    assert done["status"] == "done" and done["ok"] is True
    assert [entry["file"] for entry in fake_toolchain.calls()] == ["Main.lean"]


async def test_concurrent_submissions_share_one_compiler_run(server, fake_toolchain):
    fake_toolchain.write_script(
        responses={"Main.lean": {"exit_code": 0, "diagnostics": [], "sleep_seconds": 0.5}}
    )

    async def build():
        async with server.mcp_client() as session:
            return await server.call_tool(session, "compile", snapshot())

    first, second = await asyncio.gather(build(), build())

    assert first["status"] == "done" and second["status"] == "done"
    assert first["build_id"] == second["build_id"]
    assert first == second
    assert [entry["file"] for entry in fake_toolchain.calls()] == ["Main.lean"]


async def test_wait_ms_zero_returns_running_immediately(server, fake_toolchain):
    fake_toolchain.write_script(
        responses={"Main.lean": {"exit_code": 0, "diagnostics": [], "sleep_seconds": 1.5}}
    )

    async with server.mcp_client() as session:
        started = time.monotonic()
        running = await server.call_tool(
            session, "compile", {**snapshot(), "wait_ms": 0}
        )
        elapsed = time.monotonic() - started

        assert running["status"] == "running"
        assert elapsed < 0.3, "wait_ms=0 must not wait for the build"
        await server.call_tool(session, "cancel_build", {"build_id": running["build_id"]})


async def test_cancel_stops_the_build_and_get_build_reports_cancelled(
    server, fake_toolchain
):
    fake_toolchain.write_script(
        responses={"Main.lean": {"exit_code": 0, "diagnostics": [], "sleep_seconds": 30}}
    )

    async with server.mcp_client() as session:
        running = await server.call_tool(
            session, "compile", {**snapshot(), "wait_ms": 0}
        )
        assert running["status"] == "running"
        build_id = running["build_id"]

        deadline = time.monotonic() + 5.0
        while not fake_toolchain.calls() and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        calls = fake_toolchain.calls()
        assert len(calls) == 1, "the compiler should have started"

        assert await server.call_tool(
            session, "cancel_build", {"build_id": build_id}
        ) == {"status": "cancelled"}

        assert await wait_until_gone(calls[0]["pid"]), "the compiler must be killed"

        is_error, error = await call(server, session, "get_build", {"build_id": build_id})
        assert is_error is True
        assert error["code"] == "build_cancelled"

        assert await server.call_tool(
            session, "cancel_build", {"build_id": build_id}
        ) == {"status": "not_found"}, "a second cancel stops nothing"


async def test_cancelling_a_queued_build_never_starts_the_compiler(
    start_server, fake_toolchain, monkeypatch
):
    monkeypatch.setenv("MINERVA_MAX_CONCURRENT_BUILDS", "1")
    fake_toolchain.write_script(
        responses={
            "First.lean": {"exit_code": 0, "diagnostics": [], "sleep_seconds": 30},
            "Second.lean": {"exit_code": 0, "diagnostics": [], "sleep_seconds": 0.2},
        }
    )
    server = start_server()

    async with server.mcp_client() as session:
        first = await server.call_tool(session, "compile", {**snapshot("First.lean"), "wait_ms": 0})
        second = await server.call_tool(session, "compile", {**snapshot("Second.lean"), "wait_ms": 0})
        assert first["status"] == "running" and second["status"] == "running"

        assert await server.call_tool(
            session, "cancel_build", {"build_id": second["build_id"]}
        ) == {"status": "cancelled"}
        assert [entry["file"] for entry in fake_toolchain.calls()] == ["First.lean"], (
            "a queued build must be cancelled before it reaches the compiler"
        )

        is_error, error = await call(
            server, session, "get_build", {"build_id": second["build_id"]}
        )
        assert is_error is True and error["code"] == "build_cancelled"

        await server.call_tool(session, "cancel_build", {"build_id": first["build_id"]})


async def test_cancelling_a_running_build_releases_its_concurrency_slot(
    start_server, fake_toolchain, monkeypatch
):
    monkeypatch.setenv("MINERVA_MAX_CONCURRENT_BUILDS", "1")
    fake_toolchain.write_script(
        responses={
            "First.lean": {"exit_code": 0, "diagnostics": [], "sleep_seconds": 30},
            "Second.lean": {"exit_code": 0, "diagnostics": [], "sleep_seconds": 0.05},
        }
    )
    server = start_server()

    async with server.mcp_client() as session:
        first = await server.call_tool(session, "compile", {**snapshot("First.lean"), "wait_ms": 0})
        second = await server.call_tool(session, "compile", {**snapshot("Second.lean"), "wait_ms": 0})
        assert first["status"] == "running" and second["status"] == "running"

        await server.call_tool(session, "cancel_build", {"build_id": first["build_id"]})

        done = await wait_for_build(server, session, second["build_id"], {"done"})

    assert done["ok"] is True
    assert [entry["file"] for entry in fake_toolchain.calls()] == ["First.lean", "Second.lean"]


async def test_cancel_after_completion_is_a_no_op(server, fake_toolchain):
    fake_toolchain.write_script()

    async with server.mcp_client() as session:
        done = await server.call_tool(session, "compile", snapshot())
        assert done["status"] == "done"

        assert await server.call_tool(
            session, "cancel_build", {"build_id": done["build_id"]}
        ) == {"status": "not_found"}
        stored = await server.call_tool(session, "get_build", {"build_id": done["build_id"]})

    assert stored == done


async def test_unknown_build_id_is_build_not_found(server):
    unknown = "0" * 64

    async with server.mcp_client() as session:
        is_error, error = await call(server, session, "get_build", {"build_id": unknown})
        cancelled = await server.call_tool(
            session, "cancel_build", {"build_id": unknown}
        )

    assert is_error is True
    assert error["code"] == "build_not_found"
    assert cancelled == {"status": "not_found"}


async def test_a_malformed_build_id_is_reported_as_not_found(server):
    malformed = "not-a-build-id"

    async with server.mcp_client() as session:
        is_error, error = await call(server, session, "get_build", {"build_id": malformed})
        cancelled = await server.call_tool(
            session, "cancel_build", {"build_id": malformed}
        )

    assert is_error is True
    assert error["code"] == "build_not_found"
    assert error["status"] == "error"
    assert cancelled == {"status": "not_found"}
