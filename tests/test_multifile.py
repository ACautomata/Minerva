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


async def test_leading_whitespace_before_import_is_tolerated(server, fake_toolchain):
    fake_toolchain.write_script()
    lib = "    import Std\n\ndef lib : Nat := 1\n"
    main = "\timport Lib\n\ndef main : Nat := lib\n"

    async with server.mcp_client() as session:
        result = await server.call_tool(
            session,
            "compile",
            snapshot(
                {"path": "Main.lean", "content": main},
                {"path": "Lib.lean", "content": lib},
            ),
        )

    assert result["status"] == "done"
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


async def test_nested_paths_derive_dotted_module_names(server, fake_toolchain):
    fake_toolchain.write_script()
    main = "import App.Util\n\ndef main : Nat := App.Util.value\n"
    util = "import Std\n\ndef value : Nat := 7\n"

    async with server.mcp_client() as session:
        result = await server.call_tool(
            session,
            "compile",
            snapshot(
                {"path": "App/Main.lean", "content": main},
                {"path": "App/Util.lean", "content": util},
            ),
        )

    assert result["status"] == "done"
    assert [call["file"] for call in fake_toolchain.calls()] == [
        "App/Util.lean",
        "App/Main.lean",
    ]


async def test_imports_within_a_first_level_environment_package_are_allowed(server, fake_toolchain):
    fake_toolchain.write_script()
    source = "import Lean.Elab.Command\n\ndef x : Nat := 0\n"

    async with server.mcp_client() as session:
        result = await server.call_tool(
            session,
            "compile",
            snapshot({"path": "Main.lean", "content": source}),
        )

    assert result["status"] == "done"
    assert len(fake_toolchain.calls()) == 1


async def test_import_outside_snapshot_and_environment_is_rejected_before_compile(server, fake_toolchain):
    fake_toolchain.write_script()
    source = "import Mathlib.Tactic\n\ndef x : Nat := 0\n"

    async with server.mcp_client() as session:
        error = await call_error(
            session,
            server,
            snapshot({"path": "Main.lean", "content": source}),
        )

    assert error["status"] == "error"
    assert error["code"] == "import_not_found"
    assert error["message"]
    assert fake_toolchain.calls() == []


async def test_import_cycle_is_rejected_before_compile(server, fake_toolchain):
    fake_toolchain.write_script()

    async with server.mcp_client() as session:
        error = await call_error(
            session,
            server,
            snapshot(
                {"path": "A.lean", "content": "import B\n\ndef a : Nat := 1\n"},
                {"path": "B.lean", "content": "import A\n\ndef b : Nat := 1\n"},
                roots=["A"],
            ),
        )

    assert error["status"] == "error"
    assert error["code"] == "import_cycle"
    assert error["message"]
    assert fake_toolchain.calls() == []


async def test_diagnostics_are_attributed_to_their_own_file(server, fake_toolchain):
    fake_toolchain.write_script(
        responses={
            "Lib.lean": {
                "exit_code": 1,
                "diagnostics": [
                    {
                        "severity": "error",
                        "data": "unknown identifier 'value'",
                        "pos": {"line": 1, "column": 4},
                        "endPos": {"line": 1, "column": 9},
                    }
                ],
            },
            "Main.lean": {
                "exit_code": 0,
                "diagnostics": [
                    {
                        "severity": "warning",
                        "data": "unused variable `x`",
                        "pos": {"line": 2, "column": 4},
                        "endPos": {"line": 2, "column": 5},
                    }
                ],
            },
        }
    )
    # Both files are independent so that the failing one does not suppress the
    # other; suppressing a failing module's dependents is covered by the
    # incremental-cache tests.
    independent_main = "def main : Nat := 1\n"

    async with server.mcp_client() as session:
        result = await server.call_tool(
            session,
            "compile",
            snapshot(
                {"path": "Main.lean", "content": independent_main},
                {"path": "Lib.lean", "content": LIB_SOURCE},
            ),
        )

    assert result["ok"] is False
    assert [(item["file"], item["severity"]) for item in result["diagnostics"]] == [
        ("Lib.lean", "error"),
        ("Main.lean", "warning"),
    ]


async def test_independent_roots_are_ordered_lexicographically(server, fake_toolchain):
    fake_toolchain.write_script()

    async with server.mcp_client() as session:
        result = await server.call_tool(
            session,
            "compile",
            snapshot(
                {"path": "B.lean", "content": "def b : Nat := 2\n"},
                {"path": "A.lean", "content": "def a : Nat := 1\n"},
                roots=["B", "A"],
            ),
        )

    assert result["status"] == "done"
    assert [call["file"] for call in fake_toolchain.calls()] == ["A.lean", "B.lean"]


async def test_one_import_line_may_name_several_modules(server, fake_toolchain):
    fake_toolchain.write_script()
    main = "import Lib Util\n\ndef main : Nat := Lib.lib + Util.util\n"
    lib = "import Std\n\ndef lib : Nat := 1\n"
    util = "import Std\n\ndef util : Nat := 2\n"
    files = (
        {"path": "Main.lean", "content": main},
        {"path": "Lib.lean", "content": lib},
        {"path": "Util.lean", "content": util},
    )

    async with server.mcp_client() as session:
        inferred = await server.call_tool(session, "compile", snapshot(*files))
        explicit = await server.call_tool(session, "compile", snapshot(*files, roots=["Main"]))

    assert inferred["status"] == "done"
    assert inferred["ok"] is True
    assert inferred["build_id"] == explicit["build_id"]
    assert [call["file"] for call in fake_toolchain.calls()] == [
        "Lib.lean",
        "Util.lean",
        "Main.lean",
    ]


async def test_import_with_a_trailing_comment_is_still_an_import(server, fake_toolchain):
    fake_toolchain.write_script()
    main = "import Lib -- the helper module\n\ndef main : Nat := Lib.lib\n"
    lib = "import Std\n\ndef lib : Nat := 1\n"
    files = (
        {"path": "Main.lean", "content": main},
        {"path": "Lib.lean", "content": lib},
    )

    async with server.mcp_client() as session:
        inferred = await server.call_tool(session, "compile", snapshot(*files))
        explicit = await server.call_tool(session, "compile", snapshot(*files, roots=["Main"]))

    assert inferred["status"] == "done"
    assert inferred["build_id"] == explicit["build_id"]
    assert [call["file"] for call in fake_toolchain.calls()] == ["Lib.lean", "Main.lean"]


async def test_every_module_on_an_import_line_is_checked(server, fake_toolchain):
    fake_toolchain.write_script()
    source = "import Std Ghost\n\ndef main : Nat := 1\n"

    async with server.mcp_client() as session:
        error = await call_error(
            session,
            server,
            snapshot({"path": "Main.lean", "content": source}),
        )

    assert error["code"] == "import_not_found"
    assert fake_toolchain.calls() == []


async def test_an_import_before_a_comment_is_checked(server, fake_toolchain):
    fake_toolchain.write_script()
    source = "import Ghost -- not provided\n\ndef main : Nat := 1\n"

    async with server.mcp_client() as session:
        error = await call_error(
            session,
            server,
            snapshot({"path": "Main.lean", "content": source}),
        )

    assert error["code"] == "import_not_found"
    assert fake_toolchain.calls() == []
