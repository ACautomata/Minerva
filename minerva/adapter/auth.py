import hmac
import json

from starlette.types import ASGIApp, Receive, Scope, Send

UNAUTHORIZED_CODE = -32001
"""Stable JSON-RPC server-error code for a missing or incorrect bearer token."""

HEADER_MISMATCH_CODE = -32020
"""JSON-RPC code the transport layer uses for missing/mismatched routing headers."""

PROTOCOL_VERSION_HEADER = b"mcp-protocol-version"
METHOD_HEADER = b"mcp-method"


class BearerAuthMiddleware:
    """Static bearer-token gate.

    The token comes from ``MINERVA_TOKEN`` (see ``Settings``). Rejections use
    our stable ``unauthorized`` JSON-RPC error rather than the SDK's OAuth
    challenge semantics.
    """

    def __init__(self, app: ASGIApp, token: str) -> None:
        self._app = app
        self._token = token

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and not self._authorized(scope["headers"]):
            await self._reject(scope, receive, send)
            return
        await self._app(scope, receive, send)

    def _authorized(self, headers: list[tuple[bytes, bytes]]) -> bool:
        for name, value in headers:
            if name == b"authorization":
                scheme, _, credentials = value.decode("latin-1").partition(" ")
                return scheme.lower() == "bearer" and hmac.compare_digest(credentials, self._token)
        return False

    async def _reject(self, scope: Scope, receive: Receive, send: Send) -> None:
        body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": None,
                "error": {
                    "code": UNAUTHORIZED_CODE,
                    "message": "unauthorized",
                    "data": {"code": "unauthorized"},
                },
            }
        ).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"www-authenticate", b"Bearer"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


class MCPTransportMiddleware:
    """Enforce the stateless HTTP transport rules the MCP server exposes.

    The endpoint accepts POST only: GET and DELETE are 405. Every POST must
    carry ``MCP-Protocol-Version``; absent routing headers are rejected with
    the same JSON-RPC code the SDK uses for header mismatches.
    """

    def __init__(self, app: ASGIApp, path: str = "/mcp") -> None:
        self._app = app
        self._path = path

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] != self._path:
            await self._app(scope, receive, send)
            return

        if scope["method"] in ("GET", "DELETE"):
            await self._send_status(405, [(b"allow", b"POST")], send)
            return

        if scope["method"] == "POST":
            headers = scope["headers"]
            if self._header(headers, PROTOCOL_VERSION_HEADER) is None:
                await self._send_error(
                    400,
                    "missing MCP-Protocol-Version header",
                    send,
                )
                return
            if self._header(headers, METHOD_HEADER) is None:
                await self._send_error(
                    400,
                    "missing Mcp-Method header",
                    send,
                )
                return

        await self._app(scope, receive, send)

    def _header(self, headers: list[tuple[bytes, bytes]], name: bytes) -> bytes | None:
        return next((value for key, value in headers if key == name), None)

    async def _send_error(self, status: int, message: str, send: Send) -> None:
        body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": HEADER_MISMATCH_CODE, "message": message},
            }
        ).encode("utf-8")
        await self._send_status(
            status,
            [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode("ascii"))],
            send,
            body,
        )

    async def _send_status(
        self,
        status: int,
        headers: list[tuple[bytes, bytes]],
        send: Send,
        body: bytes = b"",
    ) -> None:
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})
