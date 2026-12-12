"""Upgrade and retention, observed through the MCP endpoint and the cache tree.

The shared olean cache outlives any one environment: a new ``environment_id``
starts empty (source hashes are environment-independent, so clients never
re-upload), and trees of environments the process no longer serves are reclaimed
once they are old enough.
"""

import hashlib
import json
import os
import time

DAY = 24 * 60 * 60

LIB_SOURCE = "import Std\n\ndef lib : Nat := 1\n"
MAIN_SOURCE = "import Lib\n\ndef main : Nat := lib\n"


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def snapshot(files):
    return {"snapshot": {"files": files}}


def source_files():
    return [
        {"path": "Lib.lean", "content": LIB_SOURCE},
        {"path": "Main.lean", "content": MAIN_SOURCE},
    ]


def manifest_only_files():
    return [
        {"path": "Lib.lean", "sha256": digest(LIB_SOURCE)},
        {"path": "Main.lean", "sha256": digest(MAIN_SOURCE)},
    ]


def seed_environment(cache_dir, environment_id, *, age_seconds):
    """Create a plausible per-environment olean tree with a backdated mtime."""
    key = hashlib.sha256(environment_id.encode("utf-8")).hexdigest()
    directory = cache_dir / "olean" / environment_id / key[:2]
    directory.mkdir(parents=True, exist_ok=True)
    olean = directory / f"{key}.olean"
    metadata = directory / f"{key}.json"
    olean.write_bytes(b"olean:" + key.encode("ascii"))
    metadata.write_text(
        json.dumps({"module": "Seed", "path": "Seed.lean", "diagnostics": []}),
        encoding="utf-8",
    )
    stamp = time.time() - age_seconds
    for path in (olean, metadata, directory, directory.parent):
        os.utime(path, (stamp, stamp))
    return directory.parent


def backdate_tree(path, age_seconds):
    stamp = time.time() - age_seconds
    os.utime(path, (stamp, stamp))
    for child in sorted(path.rglob("*")):
        os.utime(child, (stamp, stamp))


async def test_a_client_manifest_survives_an_upgrade_without_stale_oleans(
    start_server, fake_toolchain, content_cache_dir
):
    fake_toolchain.write_script(version="4.36.0")
    old_server = start_server()
    async with old_server.mcp_client() as session:
        old_environment = await old_server.call_tool(session, "environment", {})
        first = await old_server.call_tool(session, "compile", snapshot(source_files()))

    assert first["status"] == "done"
    assert [call["file"] for call in fake_toolchain.calls()] == ["Lib.lean", "Main.lean"]

    fake_toolchain.write_script(version="4.35.0")
    fake_toolchain.clear_calls()
    new_server = start_server()
    async with new_server.mcp_client() as session:
        new_environment = await new_server.call_tool(session, "environment", {})
        upgraded = await new_server.call_tool(
            session, "compile", snapshot(manifest_only_files())
        )

    # Source hashes are environment-independent: the client re-uploads nothing.
    assert upgraded["status"] == "done"
    assert upgraded["environment_id"] == new_environment["environment_id"]
    assert new_environment["environment_id"] != old_environment["environment_id"]
    # A new environment id is a cache miss even though the sources are unchanged.
    assert [call["file"] for call in fake_toolchain.calls()] == ["Lib.lean", "Main.lean"]
    assert upgraded["build_id"] != first["build_id"]


async def test_startup_reclaims_environments_older_than_seven_days(
    start_server, fake_toolchain, content_cache_dir
):
    fake_toolchain.write_script(version="4.36.0")
    server = start_server()
    async with server.mcp_client() as session:
        current = (await server.call_tool(session, "environment", {}))["environment_id"]
        await server.call_tool(
            session,
            "compile",
            snapshot([{"path": "Main.lean", "content": "import Std\n"}]),
        )

    current_tree = content_cache_dir / "olean" / current
    assert current_tree.is_dir()
    stale = seed_environment(content_cache_dir, "1" * 64, age_seconds=8 * DAY)
    recent = seed_environment(content_cache_dir, "2" * 64, age_seconds=6 * DAY)
    backdate_tree(current_tree, 8 * DAY)

    start_server()
    assert not stale.exists()
    assert recent.exists()
    # The served environment is never reclaimed, whatever its tree's age.
    assert current_tree.exists()

    # Reclamation is idempotent: a second restart changes nothing and succeeds.
    start_server()
    assert not stale.exists()
    assert recent.exists()
    assert current_tree.exists()


async def test_reclamation_age_is_configurable(
    start_server, fake_toolchain, content_cache_dir, monkeypatch
):
    monkeypatch.setenv("MINERVA_ENVIRONMENT_RETENTION_DAYS", "1")
    fake_toolchain.write_script(version="4.36.0")
    stale = seed_environment(content_cache_dir, "3" * 64, age_seconds=2 * DAY)
    kept = seed_environment(content_cache_dir, "4" * 64, age_seconds=60 * 60)

    start_server()

    assert not stale.exists()
    assert kept.exists()
