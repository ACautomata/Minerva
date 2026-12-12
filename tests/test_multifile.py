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
