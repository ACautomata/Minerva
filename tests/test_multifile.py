import hashlib
import json

LIB_SOURCE = "import Std\n\ndef lib : Nat := 1\n"
MAIN_SOURCE = "import Lib\n\ndef main : Nat := lib\n"


def snapshot(*files, roots=None):
    arguments = {"snapshot": {"files": list(files)}}
    if roots is not None:
        arguments["roots"] = roots
    return arguments


async def call_error(session, server, arguments):
    result = await session.call_tool("compile", arguments)
    assert result.is_error, result
    return json.loads(result.content[0].text)


async def test_multi_file_snapshot_compiles_dependencies_before_dependents(server, fake_toolchain):
    fake_toolchain.write_script()

    async with server.mcp_client() as session:
        result = await server.call_tool(
            session,
            "compile",
            snapshot(
                {"path": "Main.lean", "content": MAIN_SOURCE},
                {"path": "Lib.lean", "content": LIB_SOURCE},
            ),
        )

    assert result["status"] == "done"
    assert result["ok"] is True
    assert [call["file"] for call in fake_toolchain.calls()] == ["Lib.lean", "Main.lean"]


async def test_omitted_roots_match_the_inferred_entry_module(server, fake_toolchain):
    fake_toolchain.write_script()
    files = (
        {"path": "Main.lean", "content": MAIN_SOURCE},
        {"path": "Lib.lean", "content": LIB_SOURCE},
    )

    async with server.mcp_client() as session:
        inferred = await server.call_tool(session, "compile", snapshot(*files))
        explicit = await server.call_tool(session, "compile", snapshot(*files, roots=["Main"]))

    assert inferred["build_id"] == explicit["build_id"]


async def test_explicit_roots_compile_only_their_dependency_closure(server, fake_toolchain):
    fake_toolchain.write_script()
    scratch = "import Std\n\ndef scratch : Nat := 0\n"

    async with server.mcp_client() as session:
        result = await server.call_tool(
            session,
            "compile",
            snapshot(
                {"path": "Main.lean", "content": MAIN_SOURCE},
                {"path": "Lib.lean", "content": LIB_SOURCE},
                {"path": "Scratch.lean", "content": scratch},
                roots=["Main"],
            ),
        )

    assert result["status"] == "done"
    assert [call["file"] for call in fake_toolchain.calls()] == ["Lib.lean", "Main.lean"]


async def test_explicit_roots_may_name_a_source_path(server, fake_toolchain):
    fake_toolchain.write_script()

    async with server.mcp_client() as session:
        result = await server.call_tool(
            session,
            "compile",
            snapshot(
                {"path": "Main.lean", "content": MAIN_SOURCE},
                {"path": "Lib.lean", "content": LIB_SOURCE},
                roots=["Main.lean"],
            ),
        )

    assert result["build_id"]
    assert [call["file"] for call in fake_toolchain.calls()] == ["Lib.lean", "Main.lean"]


async def test_unknown_root_is_rejected_before_any_compile(server, fake_toolchain):
    fake_toolchain.write_script()

    async with server.mcp_client() as session:
        error = await call_error(
            session,
            server,
            snapshot({"path": "Main.lean", "content": MAIN_SOURCE}, roots=["Ghost"]),
        )

    assert error["status"] == "error"
    assert error["code"] == "root_not_found"
    assert error["message"]
    assert fake_toolchain.calls() == []
