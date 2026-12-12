import base64
import gzip
import json

import pytest

LIB_SOURCE = "import Std\n\ndef lib : Nat := 1\n"
MAIN_SOURCE = "import Lib\n\ndef main : Nat := lib\n"


def encode_payload(raw: bytes) -> str:
    return base64.b64encode(gzip.compress(raw)).decode("ascii")


def raw_archive(compressed: bytes, encoding="gzip+base64"):
    return {"encoding": encoding, "data": base64.b64encode(compressed).decode("ascii")}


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


MANIFEST = [{"path": "Main.lean", "content": MAIN_SOURCE}]


@pytest.mark.parametrize(
    "submitted",
    [
        pytest.param(
            {"encoding": "zstd+base64", "data": encode_payload(b"[]")},
            id="unknown-encoding",
        ),
        pytest.param({"data": encode_payload(b"[]")}, id="missing-encoding"),
        pytest.param({"encoding": "gzip+base64", "data": 12}, id="non-text-data"),
        pytest.param(["gzip+base64"], id="archive-is-not-an-object"),
        pytest.param(
            {"encoding": "gzip+base64", "data": "%%% not base64 %%%"},
            id="invalid-base64",
        ),
        pytest.param(
            raw_archive(b"this is not a gzip stream"),
            id="invalid-gzip",
        ),
        pytest.param(
            raw_archive(b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\x03garbage"),
            id="truncated-gzip",
        ),
        pytest.param(
            {"encoding": "gzip+base64", "data": encode_payload(b"not json")},
            id="invalid-json",
        ),
        pytest.param(
            {"encoding": "gzip+base64", "data": encode_payload(b'{"files": []}')},
            id="json-is-not-an-array",
        ),
        pytest.param(
            {"files": MANIFEST, "archive": archive(MANIFEST)},
            id="both-encodings",
        ),
    ],
)
async def test_malformed_archives_are_rejected(server, fake_toolchain, submitted):
    fake_toolchain.write_script()

    async with server.mcp_client() as session:
        error = await call_error(session, {"snapshot": {"archive": submitted}})

    assert error["status"] == "error"
    assert error["code"] == "archive_invalid"
    assert error["message"]
    assert fake_toolchain.calls() == []


async def test_archive_with_too_many_files_is_rejected(start_server, fake_toolchain, monkeypatch):
    monkeypatch.setenv("MINERVA_MAX_FILES", "2")
    fake_toolchain.write_script()
    server = start_server()
    files = [{"path": f"File{index}.lean", "content": "def x := 1\n"} for index in range(3)]

    async with server.mcp_client() as session:
        error = await call_error(session, snapshot(files))

    assert error["status"] == "error"
    assert error["code"] == "too_many_files"
    assert error["message"]
    assert fake_toolchain.calls() == []


async def test_archive_within_the_file_limit_is_accepted(start_server, fake_toolchain, monkeypatch):
    monkeypatch.setenv("MINERVA_MAX_FILES", "2")
    fake_toolchain.write_script()
    server = start_server()
    files = [{"path": f"File{index}.lean", "content": "def x := 1\n"} for index in range(2)]

    async with server.mcp_client() as session:
        result = await server.call_tool(session, "compile", snapshot(files))

    assert result["status"] == "done"
    assert len(fake_toolchain.calls()) == 2


async def test_archive_expanding_beyond_the_source_limit_is_rejected(
    start_server, fake_toolchain, monkeypatch
):
    monkeypatch.setenv("MINERVA_MAX_SOURCE_BYTES", "1024")
    monkeypatch.setenv("MINERVA_MAX_COMPRESSION_RATIO", "100000")
    fake_toolchain.write_script()
    server = start_server()
    files = [{"path": "Main.lean", "content": "a" * 4096}]

    async with server.mcp_client() as session:
        error = await call_error(session, snapshot(files))

    assert error["status"] == "error"
    assert error["code"] == "input_too_large"
    assert error["message"]
    assert fake_toolchain.calls() == []


async def test_archive_exceeding_the_compression_ratio_is_rejected(
    start_server, fake_toolchain, monkeypatch
):
    monkeypatch.setenv("MINERVA_MAX_COMPRESSION_RATIO", "10")
    fake_toolchain.write_script()
    server = start_server()
    files = [{"path": "Main.lean", "content": "a" * 4096}]

    async with server.mcp_client() as session:
        error = await call_error(session, snapshot(files))

    assert error["status"] == "error"
    assert error["code"] == "input_too_large"
    assert error["message"]
    assert fake_toolchain.calls() == []
