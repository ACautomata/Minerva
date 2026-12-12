import json

FILE = "Main.lean"
SOURCE = "def x := 1\n"


def diagnostic(severity="warning", message="unused variable", line=1, column=0, end_line=None, end_column=None):
    return {
        "caption": "",
        "data": message,
        "endPos": {
            "column": column if end_column is None else end_column,
            "line": line if end_line is None else end_line,
        },
        "fileName": FILE,
        "isSilent": False,
        "keepFullRange": False,
        "kind": "[anonymous]",
        "pos": {"column": column, "line": line},
        "severity": severity,
    }


def compile_snapshot():
    return {"snapshot": {"files": [{"path": FILE, "content": SOURCE}]}}


async def test_diagnostic_positions_are_one_based(server, fake_toolchain):
    fake_toolchain.write_script(
        responses={
            FILE: {
                "exit_code": 1,
                "diagnostics": [
                    diagnostic(
                        severity="error",
                        message="Type mismatch",
                        line=2,
                        column=15,
                        end_line=3,
                        end_column=4,
                    )
                ],
            }
        }
    )

    async with server.mcp_client() as session:
        result = await server.call_tool(session, "compile", compile_snapshot())

    assert result["ok"] is False
    assert result["diagnostics"] == [
        {
            "file": FILE,
            "line": 2,
            "column": 16,
            "endLine": 3,
            "endColumn": 5,
            "severity": "error",
            "message": "Type mismatch",
        }
    ]


async def test_sorry_warnings_are_counted_without_failing_the_build(server, fake_toolchain):
    fake_toolchain.write_script(
        responses={
            FILE: {
                "exit_code": 0,
                "diagnostics": [
                    diagnostic(message="declaration uses `sorry`"),
                    diagnostic(message="declaration uses `sorry`"),
                    diagnostic(message="unused variable `x`"),
                ],
            }
        }
    )

    async with server.mcp_client() as session:
        result = await server.call_tool(session, "compile", compile_snapshot())

    assert result["ok"] is True
    assert result["sorry_count"] == 2
    assert len(result["diagnostics"]) == 3


async def test_ok_is_false_when_any_diagnostic_is_an_error(server, fake_toolchain):
    fake_toolchain.write_script(
        responses={
            FILE: {
                "exit_code": 1,
                "diagnostics": [
                    diagnostic(message="declaration uses `sorry`"),
                    diagnostic(severity="error", message="unknown identifier"),
                ],
            }
        }
    )

    async with server.mcp_client() as session:
        result = await server.call_tool(session, "compile", compile_snapshot())

    assert result["ok"] is False
    assert result["sorry_count"] == 1


async def test_diagnostics_are_capped_at_200_items(server, fake_toolchain):
    fake_toolchain.write_script(
        responses={
            FILE: {
                "exit_code": 0,
                "diagnostics": [diagnostic(message=f"note {index}") for index in range(201)],
            }
        }
    )

    async with server.mcp_client() as session:
        result = await server.call_tool(session, "compile", compile_snapshot())

    assert len(result["diagnostics"]) == 200
    assert result["dropped"] == 1


async def test_diagnostics_are_capped_at_64_kib(server, fake_toolchain):
    fake_toolchain.write_script(
        responses={
            FILE: {
                "exit_code": 0,
                "diagnostics": [diagnostic(message="x" * 20000) for _ in range(4)],
            }
        }
    )

    async with server.mcp_client() as session:
        result = await server.call_tool(session, "compile", compile_snapshot())

    assert len(result["diagnostics"]) == 3
    assert result["dropped"] == 1
    assert sum(len(json.dumps(item)) for item in result["diagnostics"]) <= 64 * 1024


async def test_ok_still_sees_errors_that_are_dropped(server, fake_toolchain):
    diagnostics = [diagnostic(message=f"note {index}") for index in range(200)]
    diagnostics.append(diagnostic(severity="error", message="unknown identifier"))
    fake_toolchain.write_script(
        responses={FILE: {"exit_code": 1, "diagnostics": diagnostics}}
    )

    async with server.mcp_client() as session:
        result = await server.call_tool(session, "compile", compile_snapshot())

    assert result["dropped"] == 1
    assert result["ok"] is False
