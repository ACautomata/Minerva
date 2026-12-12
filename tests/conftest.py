import json
import os
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx2
import pytest
import uvicorn
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

from minerva.adapter.mcp_server import MinervaServer
from minerva.config import Settings

FAKE_LEAN_DIR = Path(__file__).resolve().parent / "fake_lean"
TEST_TOKEN = "test-token"


class FakeToolchain:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.script_path = root / "script.json"
        self.log_path = root / "calls.jsonl"

    def write_script(self, version="4.36.0", responses=None, default=None, prefix=None):
        script = {
            "version": version,
            "responses": responses or {},
            "default": default or {"exit_code": 0, "diagnostics": []},
        }
        if prefix is not None:
            script["prefix"] = str(prefix)
        self.script_path.write_text(json.dumps(script), encoding="utf-8")

    def calls(self):
        if not self.log_path.exists():
            return []
        return [
            json.loads(line)
            for line in self.log_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def clear_calls(self):
        if self.log_path.exists():
            self.log_path.unlink()


class RunningServer:
    def __init__(self, app, token: str) -> None:
        self.base_url = ""
        self._token = token
        self._server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", lifespan="on")
        )
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self._server.run, daemon=True)
        self._thread.start()
        deadline = time.monotonic() + 15
        while not self._server.started:
            if not self._thread.is_alive():
                raise RuntimeError("uvicorn server exited during startup")
            if time.monotonic() > deadline:
                raise RuntimeError("uvicorn server did not start in time")
            time.sleep(0.01)
        port = self._server.servers[0].sockets[0].getsockname()[1]
        self.base_url = f"http://127.0.0.1:{port}/mcp"
        return self

    def stop(self):
        self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=15)

    def headers(self):
        return {"Authorization": f"Bearer {self._token}"}

    @asynccontextmanager
    async def mcp_client(self):
        async with httpx2.AsyncClient(headers=self.headers()) as client:
            async with streamable_http_client(self.base_url, http_client=client) as (
                read_stream,
                write_stream,
            ):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.discover()
                    yield session

    async def call_tool(self, session: ClientSession, name: str, arguments: dict):
        result = await session.call_tool(name, arguments)
        assert not result.is_error, result
        return json.loads(result.content[0].text)


@pytest.fixture
def fake_toolchain(tmp_path, monkeypatch):
    root = tmp_path / "fake-toolchain"
    root.mkdir()
    toolchain = FakeToolchain(root)
    toolchain.write_script()
    monkeypatch.setenv("PATH", f"{FAKE_LEAN_DIR}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("MINERVA_FAKE_LEAN_SCRIPT", str(toolchain.script_path))
    monkeypatch.setenv("MINERVA_FAKE_LEAN_LOG", str(toolchain.log_path))
    monkeypatch.setenv("MINERVA_TOKEN", TEST_TOKEN)
    return toolchain


@pytest.fixture
def start_server(tmp_path, monkeypatch):
    # Every test gets its own build cache unless one was configured explicitly,
    # so a cached olean can never leak between tests or into the user's cache.
    if "MINERVA_CACHE_DIR" not in os.environ:
        monkeypatch.setenv("MINERVA_CACHE_DIR", str(tmp_path / "minerva-cache"))
    started = []

    def _start(token: str = TEST_TOKEN):
        settings = Settings.from_environment()
        server = RunningServer(MinervaServer(settings).asgi_app(), token)
        server.start()
        started.append(server)
        return server

    yield _start

    for server in started:
        server.stop()


@pytest.fixture
def content_cache_dir(tmp_path, monkeypatch):
    cache_dir = tmp_path / "minerva-cache"
    monkeypatch.setenv("MINERVA_CACHE_DIR", str(cache_dir))
    return cache_dir


@pytest.fixture
def server(fake_toolchain, content_cache_dir, start_server):
    return start_server()
