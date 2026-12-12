import hashlib

SOURCE = "import Std\n\ndef hello : Nat := 41 + 1\n"


async def test_compile_valid_single_file_returns_done(server, fake_toolchain):
    fake_toolchain.write_script(
        version="4.36.0",
        responses={"Hello.lean": {"exit_code": 0, "diagnostics": []}},
    )

    async with server.mcp_client() as session:
        environment = await server.call_tool(session, "environment", {})
        result = await server.call_tool(
            session,
            "compile",
            {"snapshot": {"files": [{"path": "Hello.lean", "content": SOURCE}]}},
        )

    assert result["status"] == "done"
    assert result["ok"] is True
    assert result["sorry_count"] == 0
    assert result["diagnostics"] == []
    assert result["dropped"] == 0
    assert result["environment_id"] == environment["environment_id"]
    assert result["build_id"]

    calls = fake_toolchain.calls()
    assert len(calls) == 1
    assert calls[0]["file"] == "Hello.lean"
    assert calls[0]["content_sha256"] == hashlib.sha256(SOURCE.encode("utf-8")).hexdigest()
    assert calls[0]["argv"][:2] == ["--json", "Hello.lean"]
    assert calls[0]["lean_path"].endswith("/lib/lean")


async def test_compile_reports_the_submitted_file_path(server, fake_toolchain):
    fake_toolchain.write_script(
        responses={
            "nested/Widget.lean": {
                "exit_code": 1,
                "diagnostics": [
                    {
                        "severity": "error",
                        "data": "unknown identifier 'widget'",
                        "pos": {"line": 1, "column": 4},
                        "endPos": {"line": 1, "column": 10},
                    }
                ],
            }
        }
    )

    async with server.mcp_client() as session:
        result = await server.call_tool(
            session,
            "compile",
            {"snapshot": {"files": [{"path": "nested/Widget.lean", "content": "def x := widget\n"}]}},
        )

    diagnostic = result["diagnostics"][0]
    assert diagnostic["file"] == "nested/Widget.lean"
    assert result["ok"] is False
