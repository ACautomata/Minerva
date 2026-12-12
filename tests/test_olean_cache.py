"""Per-module olean reuse, observed through the MCP endpoint.

Every assertion here is external: the returned build result and the fake
compiler's call log. A cache hit is the absence of a call for a module.
"""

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
