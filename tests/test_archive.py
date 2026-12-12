import base64
import gzip
import json

LIB_SOURCE = "import Std\n\ndef lib : Nat := 1\n"
MAIN_SOURCE = "import Lib\n\ndef main : Nat := lib\n"


def encode_payload(raw: bytes) -> str:
    return base64.b64encode(gzip.compress(raw)).decode("ascii")


def archive(files):
    raw = json.dumps(files, separators=(",", ":")).encode("utf-8")
    return {"encoding": "gzip+base64", "data": encode_payload(raw)}


def snapshot(files, roots=None, encoding="archive"):
    submitted = (
        {"archive": archive(files)} if encoding == "archive" else {"files": files}
    )
    arguments = {"snapshot": submitted}
    if roots is not None:
        arguments["roots"] = roots
    return arguments


async def call_error(session, arguments):
    result = await session.call_tool("compile", arguments)
    assert result.is_error, result
    return json.loads(result.content[0].text)


async def test_archive_submission_builds_identically_to_inline_files(server, fake_toolchain):
    fake_toolchain.write_script(
        responses={
            "Main.lean": {
                "exit_code": 0,
                "diagnostics": [
                    {
                        "caption": "",
                        "data": "unused variable `main`",
                        "endPos": {"column": 4, "line": 3},
                        "fileName": "Main.lean",
                        "isSilent": False,
                        "keepFullRange": False,
                        "kind": "[anonymous]",
                        "pos": {"column": 4, "line": 3},
                        "severity": "warning",
                    }
                ],
            }
        }
    )
    files = [
        {"path": "Main.lean", "content": MAIN_SOURCE},
        {"path": "Lib.lean", "content": LIB_SOURCE},
    ]

    async with server.mcp_client() as session:
        inline = await server.call_tool(session, "compile", snapshot(files, encoding="files"))
        uploaded = await server.call_tool(session, "compile", snapshot(files))

    assert inline["status"] == "done"
    assert uploaded["status"] == "done"
    assert uploaded["build_id"] == inline["build_id"]
    assert uploaded["diagnostics"] == inline["diagnostics"]
    assert uploaded["ok"] == inline["ok"]
    assert uploaded["sorry_count"] == inline["sorry_count"]


async def test_path_validation_still_applies_inside_the_archive(server, fake_toolchain):
    fake_toolchain.write_script()

    async with server.mcp_client() as session:
        error = await call_error(
            session,
            snapshot([{"path": "../x.lean", "content": "def x := 1\n"}]),
        )

    assert error["status"] == "error"
    assert error["code"] == "path_invalid"
    assert error["message"]
    assert fake_toolchain.calls() == []
