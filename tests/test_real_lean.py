"""Real-Lean integration suite: the same MCP seam, without the fake compiler.

The rest of the suite replaces ``lean`` with a scripted stand-in; this module
uses the binary the environment actually installed. It compiles a two-module
snapshot against the bare toolchain (``import Std``), so it finishes in seconds
and never touches Mathlib.

The test skips cleanly when no Lean binary is on ``PATH``. A deployment that
points ``MINERVA_LEAN_BIN`` at an absolute binary is covered by setting the same
variable here.
"""

import os
import re
import shutil

import pytest

LEAN_BIN = os.environ.get("MINERVA_LEAN_BIN", "lean")
LEAN_PATH = shutil.which(LEAN_BIN)

pytestmark = pytest.mark.skipif(
    LEAN_PATH is None, reason=f"no Lean binary named {LEAN_BIN!r} is on PATH"
)

LIB_SOURCE = "import Std\n\ndef value : Nat := 41\n"
# A genuine type error: the string literal sits at 0-based column 20 of line 3,
# so the contract's 1-based column is 21. Lean already reports 1-based lines.
MAIN_SOURCE = 'import Lib\n\ndef broken : Nat := "hello"\n'


async def test_real_lean_compiles_a_multi_file_snapshot_with_structured_diagnostics(
    start_server, monkeypatch, tmp_path
):
    monkeypatch.setenv("MINERVA_LEAN_BIN", LEAN_PATH)
    monkeypatch.setenv("MINERVA_CACHE_DIR", str(tmp_path / "minerva-cache"))
    monkeypatch.delenv("MINERVA_ENVIRONMENT_MANIFEST", raising=False)
    monkeypatch.setenv("MINERVA_TOKEN", "test-token")
    server = start_server()

    async with server.mcp_client() as session:
        environment = await server.call_tool(session, "environment", {})
        result = await server.call_tool(
            session,
            "compile",
            {
                "snapshot": {
                    "files": [
                        {"path": "Main.lean", "content": MAIN_SOURCE},
                        {"path": "Lib.lean", "content": LIB_SOURCE},
                    ]
                },
                "wait_ms": 60000,
            },
        )

    assert re.fullmatch(r"\d+\.\d+\.\d+", environment["lean_version"])
    assert result["status"] == "done"
    assert result["ok"] is False
    assert result["environment_id"] == environment["environment_id"]
    assert len(result["diagnostics"]) == 1
    diagnostic = result["diagnostics"][0]
    assert diagnostic["file"] == "Main.lean"
    assert diagnostic["severity"] == "error"
    assert (diagnostic["line"], diagnostic["endLine"]) == (3, 3)
    assert diagnostic["column"] == 21
    assert diagnostic["endColumn"] == 28
    assert diagnostic["message"].startswith("Type mismatch")
