import hashlib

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
    assert [call["file"] for call in fake_toolchain.calls()] == ["Main.lean"]
