import hashlib
import json

import pytest

MAIN_SOURCE = "import Std\n\ndef main : Nat := 1\n"


def snapshot(*files, roots=None):
    arguments = {"snapshot": {"files": list(files)}}
    if roots is not None:
        arguments["roots"] = roots
    return arguments


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


async def call_error(session, arguments):
    result = await session.call_tool("compile", arguments)
    assert result.is_error, result
    return json.loads(result.content[0].text)


@pytest.mark.parametrize(
    "path",
    [
        "/Main.lean",
        "../Main.lean",
        "dir/../Main.lean",
        "a//Main.lean",
        "a/./Main.lean",
        "Main.txt",
        "dir\\Main.lean",
        ".lean",
        "a/.lean",
    ],
)
async def test_invalid_paths_are_rejected(server, fake_toolchain, path):
    fake_toolchain.write_script()

    async with server.mcp_client() as session:
        error = await call_error(
            session,
            snapshot({"path": path, "content": MAIN_SOURCE}),
        )

    assert error["status"] == "error"
    assert error["code"] == "path_invalid"
    assert error["message"]
    assert fake_toolchain.calls() == []


async def test_duplicate_paths_are_rejected(server, fake_toolchain):
    fake_toolchain.write_script()

    async with server.mcp_client() as session:
        error = await call_error(
            session,
            snapshot(
                {"path": "Main.lean", "content": MAIN_SOURCE},
                {"path": "Main.lean", "content": "def other : Nat := 2\n"},
            ),
        )

    assert error["code"] == "duplicate_path"
    assert fake_toolchain.calls() == []


async def test_entry_without_content_or_digest_is_rejected(server, fake_toolchain):
    fake_toolchain.write_script()

    async with server.mcp_client() as session:
        error = await call_error(session, snapshot({"path": "Main.lean"}))

    assert error["status"] == "error"
    assert error["code"] == "missing_digest"
    assert fake_toolchain.calls() == []


async def test_content_that_disagrees_with_its_digest_is_rejected(server, fake_toolchain):
    fake_toolchain.write_script()

    async with server.mcp_client() as session:
        error = await call_error(
            session,
            snapshot(
                {
                    "path": "Main.lean",
                    "content": MAIN_SOURCE,
                    "sha256": digest("something else"),
                }
            ),
        )

    assert error["status"] == "error"
    assert error["code"] == "digest_mismatch"
    assert fake_toolchain.calls() == []


async def test_content_matching_its_digest_is_accepted(server, fake_toolchain):
    fake_toolchain.write_script()

    async with server.mcp_client() as session:
        result = await server.call_tool(
            session,
            "compile",
            snapshot(
                {
                    "path": "Main.lean",
                    "content": MAIN_SOURCE,
                    "sha256": digest(MAIN_SOURCE),
                }
            ),
        )

    assert result["status"] == "done"
    assert len(fake_toolchain.calls()) == 1


async def test_digest_only_entries_ask_for_content_without_compiling(server, fake_toolchain):
    fake_toolchain.write_script()

    async with server.mcp_client() as session:
        result = await server.call_tool(
            session,
            "compile",
            snapshot({"path": "Main.lean", "sha256": digest(MAIN_SOURCE)}),
        )

    assert result == {"status": "need_content", "missing": ["Main.lean"]}
    assert fake_toolchain.calls() == []


async def test_need_content_lists_every_missing_path_in_manifest_order(server, fake_toolchain):
    fake_toolchain.write_script()

    async with server.mcp_client() as session:
        result = await server.call_tool(
            session,
            "compile",
            snapshot(
                {"path": "Lib.lean", "sha256": digest("def lib : Nat := 1\n")},
                {"path": "Main.lean", "sha256": digest(MAIN_SOURCE)},
            ),
        )

    assert result == {
        "status": "need_content",
        "missing": ["Lib.lean", "Main.lean"],
    }
    assert fake_toolchain.calls() == []


async def test_inline_manifest_above_the_default_file_limit_is_rejected(server, fake_toolchain):
    fake_toolchain.write_script()
    files = [{"path": f"File{index}.lean", "content": "def x := 1\n"} for index in range(2001)]

    async with server.mcp_client() as session:
        error = await call_error(session, snapshot(*files))

    assert error["status"] == "error"
    assert error["code"] == "too_many_files"
    assert error["message"]
    assert fake_toolchain.calls() == []


async def test_inline_manifest_exceeding_the_source_byte_limit_is_rejected(
    start_server, fake_toolchain, monkeypatch
):
    monkeypatch.setenv("MINERVA_MAX_SOURCE_BYTES", "64")
    fake_toolchain.write_script()
    server = start_server()

    async with server.mcp_client() as session:
        error = await call_error(
            session,
            snapshot({"path": "Main.lean", "content": "def x := 1\n" * 20}),
        )

    assert error["status"] == "error"
    assert error["code"] == "input_too_large"
    assert error["message"]
    assert fake_toolchain.calls() == []
