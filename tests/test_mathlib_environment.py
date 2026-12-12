"""Mathlib-scale environment smoke test.

Deselected by default (``addopts = -m 'not mathlib'`` in ``pyproject.toml``).
Run it against an image produced by ``environments/build-mathlib-environment.sh``
(or any host with a Mathlib environment installed and declared)::

    MINERVA_MATHLIB_SMOKE=1 \\
    MINERVA_ENVIRONMENT_MANIFEST=environments/mathlib.json \\
    pytest -m mathlib tests/test_mathlib_environment.py

The test speaks to the MCP endpoint like every other test; it asserts that
``environment()`` advertises Mathlib and that ``import Mathlib`` compiles.
"""

import os
import shutil

import pytest

from minerva.config import Settings

pytestmark = pytest.mark.mathlib

SOURCE = "import Mathlib\n\ndef smoke : Nat := 1 + 1\n"


def mathlib_settings():
    if os.environ.get("MINERVA_MATHLIB_SMOKE") != "1":
        pytest.skip("set MINERVA_MATHLIB_SMOKE=1 to run against a Mathlib environment")
    if not os.environ.get("MINERVA_ENVIRONMENT_MANIFEST"):
        pytest.skip("MINERVA_ENVIRONMENT_MANIFEST must point at a Mathlib manifest")
    settings = Settings.from_environment()
    if shutil.which(settings.lean_bin) is None:
        pytest.skip(f"the configured Lean binary is not on PATH: {settings.lean_bin}")
    return settings


async def test_import_mathlib_compiles_in_a_full_environment(start_server):
    settings = mathlib_settings()
    server = start_server(token=settings.token)

    async with server.mcp_client() as session:
        environment = await server.call_tool(session, "environment", {})
        result = await server.call_tool(
            session,
            "compile",
            {"snapshot": {"files": [{"path": "Smoke.lean", "content": SOURCE}]}},
        )

    assert "Mathlib" in [package["name"] for package in environment["packages"]]
    assert result["status"] == "done"
    assert result["ok"] is True
    assert result["environment_id"] == environment["environment_id"]
