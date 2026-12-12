import hashlib
import json
from pathlib import Path

MAIN_SOURCE = "import Std\n\ndef main : Nat := 1\n"
LIB_SOURCE = "import Std\n\ndef lib : Nat := 1\n"


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def snapshot(*files, roots=None):
    arguments = {"snapshot": {"files": list(files)}}
    if roots is not None:
        arguments["roots"] = roots
    return arguments


async def test_digest_only_resubmission_after_upload_builds_without_new_content(
    server, fake_toolchain
):
    fake_toolchain.write_script()
    manifest = snapshot({"path": "Main.lean", "sha256": digest(MAIN_SOURCE)})

    async with server.mcp_client() as session:
        asked = await server.call_tool(session, "compile", manifest)
        assert asked == {"status": "need_content", "missing": ["Main.lean"]}
        assert fake_toolchain.calls() == []

        uploaded = await server.call_tool(
            session,
            "compile",
            snapshot({"path": "Main.lean", "content": MAIN_SOURCE, "sha256": digest(MAIN_SOURCE)}),
        )
        assert uploaded["status"] == "done"

        fake_toolchain.clear_calls()
        remembered = await server.call_tool(session, "compile", manifest)

    assert remembered["status"] == "done"
    # The uploaded snapshot was compiled once; the digest-only resubmission is
    # served entirely from the per-module olean cache.
    assert fake_toolchain.calls() == []


async def test_chunked_rounds_build_only_once_every_content_has_arrived(
    server, fake_toolchain
):
    fake_toolchain.write_script()
    util = "import Std\n\ndef util : Nat := 0\n"
    app = "import Lib\n\ndef app : Nat := lib\n"

    def round_with(content_path=None, content=None):
        files = []
        for path, source in (
            ("Lib.lean", LIB_SOURCE),
            ("App.lean", app),
            ("Util.lean", util),
        ):
            entry = {"path": path, "sha256": digest(source)}
            if path == content_path:
                entry["content"] = content
            files.append(entry)
        return {"snapshot": {"files": files}}

    async with server.mcp_client() as session:
        first = await server.call_tool(
            session, "compile", round_with("Lib.lean", LIB_SOURCE)
        )
        assert first == {
            "status": "need_content",
            "missing": ["App.lean", "Util.lean"],
        }
        assert fake_toolchain.calls() == []

        second = await server.call_tool(session, "compile", round_with("App.lean", app))
        assert second == {"status": "need_content", "missing": ["Util.lean"]}
        assert fake_toolchain.calls() == []

        third = await server.call_tool(session, "compile", round_with("Util.lean", util))

    assert third["status"] == "done"
    assert {call["file"] for call in fake_toolchain.calls()} == {
        "Lib.lean",
        "App.lean",
        "Util.lean",
    }


async def test_uploaded_content_survives_a_server_restart(
    server, start_server, fake_toolchain
):
    fake_toolchain.write_script()
    manifest = snapshot({"path": "Main.lean", "sha256": digest(MAIN_SOURCE)})

    async with server.mcp_client() as session:
        uploaded = await server.call_tool(
            session,
            "compile",
            snapshot({"path": "Main.lean", "content": MAIN_SOURCE}),
        )
        assert uploaded["status"] == "done"

    restarted = start_server()
    async with restarted.mcp_client() as session:
        remembered = await restarted.call_tool(session, "compile", manifest)

    assert remembered["status"] == "done"
    assert [call["file"] for call in fake_toolchain.calls()][-1] == "Main.lean"


async def test_identical_bytes_across_requests_occupy_one_blob(
    server, fake_toolchain, content_cache_dir
):
    fake_toolchain.write_script()

    async with server.mcp_client() as session:
        for path in ("First.lean", "Second.lean"):
            result = await server.call_tool(
                session,
                "compile",
                snapshot({"path": path, "content": MAIN_SOURCE}),
            )
            assert result["status"] == "done"

    blobs = sorted(
        path.relative_to(content_cache_dir)
        for path in (content_cache_dir / "content" / "sha256").rglob("*")
        if path.is_file()
    )
    sha = digest(MAIN_SOURCE)
    assert blobs == [Path("content") / "sha256" / sha[:2] / sha]


async def test_digest_mismatch_rejects_the_call_and_stores_nothing(
    server, fake_toolchain, content_cache_dir
):
    fake_toolchain.write_script()

    async with server.mcp_client() as session:
        result = await session.call_tool(
            "compile",
            snapshot(
                {
                    "path": "Main.lean",
                    "content": MAIN_SOURCE,
                    "sha256": digest("something else"),
                }
            ),
        )

    assert result.is_error
    error = json.loads(result.content[0].text)
    assert error["status"] == "error"
    assert error["code"] == "digest_mismatch"
    assert fake_toolchain.calls() == []
    content_root = content_cache_dir / "content" / "sha256"
    assert [path for path in content_root.rglob("*") if path.is_file()] == []


async def test_tool_surface_exposes_no_content_reading_tool(server):
    async with server.mcp_client() as session:
        listing = await session.list_tools()

    assert {tool.name for tool in listing.tools} == {
        "environment",
        "compile",
        "get_build",
        "cancel_build",
    }


async def test_digest_only_round_trip_keeps_the_inferred_build_id(server, fake_toolchain):
    """Inline paths+hashes and sha-only-after-upload must name the same build.

    Roots are inferred from imports, and a digest-only entry carries no imports
    until its bytes are fetched. If roots were inferred before that fetch, the
    sha-only submission would treat every module as a root and derive a
    different ``build_id`` for identical inputs.
    """
    fake_toolchain.write_script()
    util = "import Std\n\ndef util : Nat := 1\n"
    lib = "import Util\n\ndef lib : Nat := util\n"
    main = "import Lib\n\ndef main : Nat := lib\n"
    files = [
        {"path": "Main.lean", "content": main},
        {"path": "Lib.lean", "content": lib},
        {"path": "Util.lean", "content": util},
    ]
    digest_only = [
        {"path": entry["path"], "sha256": digest(entry["content"])} for entry in files
    ]

    async with server.mcp_client() as session:
        inline = await server.call_tool(session, "compile", snapshot(*files))
        uploaded = await server.call_tool(session, "compile", snapshot(*digest_only))

    assert inline["status"] == "done"
    assert uploaded["status"] == "done"
    assert uploaded["build_id"] == inline["build_id"]
    assert uploaded["diagnostics"] == inline["diagnostics"]


async def test_chunked_uploads_cannot_exceed_the_source_limit_in_total(
    start_server, fake_toolchain, monkeypatch
):
    """Each round fits the limit; the resolved snapshot is what must fit."""
    monkeypatch.setenv("MINERVA_MAX_SOURCE_BYTES", "64")
    fake_toolchain.write_script()
    server = start_server()
    first = "a" * 40
    second = "b" * 40

    def round_with(content_path, content):
        files = [
            {"path": "Lib.lean", "sha256": digest(first)},
            {"path": "Main.lean", "sha256": digest(second)},
        ]
        for entry in files:
            if entry["path"] == content_path:
                entry["content"] = content
        return {"snapshot": {"files": files}}

    async with server.mcp_client() as session:
        first_round = await server.call_tool(
            session, "compile", round_with("Lib.lean", first)
        )
        assert first_round == {"status": "need_content", "missing": ["Main.lean"]}

        result = await session.call_tool(
            "compile", round_with("Main.lean", second)
        )

    assert result.is_error
    error = json.loads(result.content[0].text)
    assert error["status"] == "error"
    assert error["code"] == "input_too_large"
    assert fake_toolchain.calls() == []
