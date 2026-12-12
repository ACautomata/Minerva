import json

import pytest


async def test_environment_is_served_over_stateless_mcp(server, fake_toolchain):
    fake_toolchain.write_script(version="4.36.0")

    async with server.mcp_client() as session:
        environment = await server.call_tool(session, "environment", {})

    assert environment["lean_version"] == "4.36.0"
    assert environment["packages"] == [{"name": "lean", "version": "4.36.0"}]
    assert environment["limits"] == {
        "max_files": 2000,
        "max_source_bytes": 32 * 1024 * 1024,
        "max_call_bytes": 16 * 1024 * 1024,
        "max_build_seconds": 600,
    }
    assert isinstance(environment["environment_id"], str)
    assert environment["environment_id"]


async def test_environment_id_is_stable_for_one_toolchain(server, fake_toolchain):
    fake_toolchain.write_script(version="4.36.0")

    async with server.mcp_client() as session:
        first = await server.call_tool(session, "environment", {})
        second = await server.call_tool(session, "environment", {})

    assert first["environment_id"] == second["environment_id"]


async def test_environment_id_is_derived_from_the_toolchain(start_server, fake_toolchain):
    fake_toolchain.write_script(version="4.36.0")
    old_server = start_server()
    async with old_server.mcp_client() as session:
        old_environment = await old_server.call_tool(session, "environment", {})

    fake_toolchain.write_script(version="4.35.0")
    new_server = start_server()
    async with new_server.mcp_client() as session:
        new_environment = await new_server.call_tool(session, "environment", {})

    assert old_environment["lean_version"] == "4.36.0"
    assert new_environment["lean_version"] == "4.35.0"
    assert old_environment["environment_id"] != new_environment["environment_id"]


DEFAULT_MODULE_ROOTS = ["Init", "Std", "Lean", "Lake"]


def write_manifest(path, *, toolchain_name="lean", module_roots=None, packages=None):
    manifest = {
        "toolchain": {
            "name": toolchain_name,
            "module_roots": list(DEFAULT_MODULE_ROOTS if module_roots is None else module_roots),
        },
        "packages": packages or [],
    }
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


async def test_environment_reports_packages_from_the_preset_manifest(
    start_server, fake_toolchain, tmp_path, monkeypatch
):
    fake_toolchain.write_script(version="4.36.0")
    manifest = write_manifest(
        tmp_path / "manifest.json",
        packages=[
            {"name": "widgets", "version": "1.2.3", "module_roots": ["LeanMain"]}
        ],
    )
    monkeypatch.setenv("MINERVA_ENVIRONMENT_MANIFEST", str(manifest))

    server = start_server()
    async with server.mcp_client() as session:
        environment = await server.call_tool(session, "environment", {})

    assert environment["lean_version"] == "4.36.0"
    assert environment["packages"] == [
        {"name": "lean", "version": "4.36.0"},
        {"name": "widgets", "version": "1.2.3"},
    ]


async def test_environment_id_changes_when_any_manifest_entry_changes(
    start_server, fake_toolchain, tmp_path, monkeypatch
):
    fake_toolchain.write_script(version="4.36.0")

    async def environment_id_for(name, packages):
        manifest = write_manifest(tmp_path / name, packages=packages)
        monkeypatch.setenv("MINERVA_ENVIRONMENT_MANIFEST", str(manifest))
        server = start_server()
        async with server.mcp_client() as session:
            environment = await server.call_tool(session, "environment", {})
        return environment["environment_id"]

    widgets = [{"name": "widgets", "version": "1.0.0", "module_roots": ["LeanMain"]}]
    base = await environment_id_for("base.json", widgets)
    version_bumped = await environment_id_for(
        "version-bumped.json",
        [{"name": "widgets", "version": "1.0.1", "module_roots": ["LeanMain"]}],
    )
    roots_changed = await environment_id_for(
        "roots-changed.json",
        [{"name": "widgets", "version": "1.0.0", "module_roots": ["LeanMain", "Std"]}],
    )
    without_package = await environment_id_for("bare.json", [])

    assert len({base, version_bumped, roots_changed, without_package}) == 4


def test_a_missing_declared_module_root_fails_server_startup(
    start_server, fake_toolchain, tmp_path, monkeypatch
):
    fake_toolchain.write_script(version="4.36.0")
    manifest = write_manifest(
        tmp_path / "manifest.json",
        packages=[{"name": "mathlib", "version": "v1", "module_roots": ["Mathlib"]}],
    )
    monkeypatch.setenv("MINERVA_ENVIRONMENT_MANIFEST", str(manifest))

    with pytest.raises(RuntimeError, match="Mathlib"):
        start_server()


async def test_the_environment_provides_only_the_declared_module_roots(
    start_server, fake_toolchain, tmp_path, monkeypatch
):
    fake_toolchain.write_script(version="4.36.0")
    manifest = write_manifest(tmp_path / "manifest.json", module_roots=["Init", "Std"])
    monkeypatch.setenv("MINERVA_ENVIRONMENT_MANIFEST", str(manifest))
    server = start_server()

    async with server.mcp_client() as session:
        allowed = await server.call_tool(
            session,
            "compile",
            {"snapshot": {"files": [{"path": "Main.lean", "content": "import Std\n"}]}},
        )
        rejected = await session.call_tool(
            "compile",
            {"snapshot": {"files": [{"path": "Other.lean", "content": "import LeanMain\n"}]}},
        )

    assert allowed["ok"] is True
    assert rejected.is_error
    error = json.loads(rejected.content[0].text)
    assert error["code"] == "import_not_found"


async def test_environment_reports_the_effective_limits(
    start_server, fake_toolchain, monkeypatch
):
    fake_toolchain.write_script(version="4.36.0")
    monkeypatch.setenv("MINERVA_MAX_FILES", "17")
    monkeypatch.setenv("MINERVA_MAX_BUILD_SECONDS", "42")
    server = start_server()

    async with server.mcp_client() as session:
        environment = await server.call_tool(session, "environment", {})

    assert environment["limits"]["max_files"] == 17
    assert environment["limits"]["max_build_seconds"] == 42
