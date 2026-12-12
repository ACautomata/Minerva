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
