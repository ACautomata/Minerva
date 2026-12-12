"""Per-module olean reuse, observed through the MCP endpoint.

Every assertion here is external: the returned build result and the fake
compiler's call log. A cache hit is the absence of a call for a module.
"""

import hashlib

LIB_SOURCE = "import Std\n\ndef lib : Nat := 1\n"
MAIN_SOURCE = "import Lib\n\ndef main : Nat := lib\n"
EXTRA_SOURCE = "import Std\n\ndef extra : Nat := 2\n"


def warning(message, line=1, column=0):
    return {
        "severity": "warning",
        "data": message,
        "pos": {"line": line, "column": column},
        "endPos": {"line": line, "column": column + 5},
    }


def snapshot(files):
    return {"snapshot": {"files": files}}


def files():
    return [
        {"path": "Main.lean", "content": MAIN_SOURCE},
        {"path": "Lib.lean", "content": LIB_SOURCE},
    ]


async def test_second_build_of_the_same_snapshot_makes_no_compiler_calls(server, fake_toolchain):
    fake_toolchain.write_script(
        responses={
            "Lib.lean": {
                "exit_code": 0,
                "diagnostics": [warning("declaration uses `sorry`")],
            },
            "Main.lean": {
                "exit_code": 0,
                "diagnostics": [warning("unused variable `main`")],
            },
        }
    )

    async with server.mcp_client() as session:
        first = await server.call_tool(session, "compile", snapshot(files()))
        assert [call["file"] for call in fake_toolchain.calls()] == ["Lib.lean", "Main.lean"]

        fake_toolchain.clear_calls()
        second = await server.call_tool(session, "compile", snapshot(files()))

    assert fake_toolchain.calls() == []
    assert second == first
    assert second["sorry_count"] == 1
    assert second["ok"] is True


async def test_changing_one_leaf_recompiles_only_that_module(server, fake_toolchain):
    fake_toolchain.write_script()

    async with server.mcp_client() as session:
        first = await server.call_tool(
            session,
            "compile",
            snapshot([*files(), {"path": "Extra.lean", "content": EXTRA_SOURCE}]),
        )
        assert first["ok"] is True

        fake_toolchain.clear_calls()
        second = await server.call_tool(
            session,
            "compile",
            snapshot([*files(), {"path": "Extra.lean", "content": EXTRA_SOURCE + "\n"}]),
        )

    assert [call["file"] for call in fake_toolchain.calls()] == ["Extra.lean"]
    assert second["ok"] is True


async def test_changing_a_depended_on_module_recompiles_it_and_its_downstream_only(
    server, fake_toolchain
):
    fake_toolchain.write_script()
    changed_lib = LIB_SOURCE + "\ndef more : Nat := 2\n"

    async with server.mcp_client() as session:
        first = await server.call_tool(
            session,
            "compile",
            snapshot([*files(), {"path": "Extra.lean", "content": EXTRA_SOURCE}]),
        )
        assert first["ok"] is True

        fake_toolchain.clear_calls()
        second = await server.call_tool(
            session,
            "compile",
            snapshot(
                [
                    {"path": "Main.lean", "content": MAIN_SOURCE},
                    {"path": "Lib.lean", "content": changed_lib},
                    {"path": "Extra.lean", "content": EXTRA_SOURCE},
                ]
            ),
        )

    assert [call["file"] for call in fake_toolchain.calls()] == ["Lib.lean", "Main.lean"]
    assert second["ok"] is True


async def test_a_failing_module_is_not_cached_and_suppresses_its_dependents(
    server, fake_toolchain
):
    fake_toolchain.write_script(
        responses={
            "Lib.lean": {
                "exit_code": 1,
                "diagnostics": [
                    {
                        "severity": "error",
                        "data": "unknown identifier 'lib'",
                        "pos": {"line": 3, "column": 0},
                        "endPos": {"line": 3, "column": 3},
                    }
                ],
            }
        }
    )

    async with server.mcp_client() as session:
        broken = await server.call_tool(session, "compile", snapshot(files()))

        assert broken["ok"] is False
        assert [item["file"] for item in broken["diagnostics"]] == ["Lib.lean"]
        assert [call["file"] for call in fake_toolchain.calls()] == ["Lib.lean"]

        # The fixed compiler now succeeds for the same source bytes: nothing was
        # cached for the failed module, and its dependent was never attempted.
        fake_toolchain.write_script()
        fake_toolchain.clear_calls()
        fixed = await server.call_tool(session, "compile", snapshot(files()))

    assert [call["file"] for call in fake_toolchain.calls()] == ["Lib.lean", "Main.lean"]
    assert fixed["ok"] is True


async def test_the_cache_is_shared_by_a_second_server_instance(
    server, start_server, fake_toolchain
):
    fake_toolchain.write_script()

    async with server.mcp_client() as session:
        first = await server.call_tool(session, "compile", snapshot(files()))

    fake_toolchain.clear_calls()
    replica = start_server()
    async with replica.mcp_client() as session:
        second = await replica.call_tool(session, "compile", snapshot(files()))

    assert fake_toolchain.calls() == []
    assert second == first


async def test_a_cached_olean_is_materialised_for_downstream_imports(server, fake_toolchain):
    fake_toolchain.write_script()

    async with server.mcp_client() as session:
        await server.call_tool(session, "compile", snapshot(files()))
        fake_toolchain.clear_calls()
        await server.call_tool(
            session,
            "compile",
            snapshot(
                [
                    {"path": "Main.lean", "content": MAIN_SOURCE + "\ndef more : Nat := 3\n"},
                    {"path": "Lib.lean", "content": LIB_SOURCE},
                ]
            ),
        )

    calls = fake_toolchain.calls()
    assert [call["file"] for call in calls] == ["Main.lean"]
    stored = b"olean:" + hashlib.sha256(LIB_SOURCE.encode("utf-8")).hexdigest().encode("ascii")
    assert calls[0]["workspace_oleans"] == {
        "Lib.olean": hashlib.sha256(stored).hexdigest(),
    }

