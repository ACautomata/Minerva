import httpx

PROTOCOL_VERSION = "2026-07-28"


def rpc_body():
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "environment",
            "arguments": {},
            "_meta": {
                "io.modelcontextprotocol/protocolVersion": PROTOCOL_VERSION,
                "io.modelcontextprotocol/clientCapabilities": {},
            },
        },
    }


def full_headers(token):
    return {
        "Authorization": f"Bearer {token}",
        "MCP-Protocol-Version": PROTOCOL_VERSION,
        "Mcp-Method": "tools/call",
        "Mcp-Name": "environment",
    }


def test_missing_bearer_token_is_unauthorized(server):
    response = httpx.post(
        server.base_url,
        json=rpc_body(),
        headers={key: value for key, value in full_headers("wrong").items() if key != "Authorization"},
    )

    assert response.status_code == 401
    error = response.json()["error"]
    assert error["message"] == "unauthorized"
    assert error["data"]["code"] == "unauthorized"
    assert isinstance(error["code"], int)


def test_wrong_bearer_token_is_unauthorized(server):
    response = httpx.post(server.base_url, json=rpc_body(), headers=full_headers("wrong"))

    assert response.status_code == 401
    assert response.json()["error"]["data"]["code"] == "unauthorized"


def test_authorized_stateless_post_succeeds(server):
    response = httpx.post(server.base_url, json=rpc_body(), headers=full_headers("test-token"))

    assert response.status_code == 200
    result = response.json()["result"]
    assert result["isError"] is False
    assert "environment_id" in result["content"][0]["text"]
    assert "mcp-session-id" not in response.headers


def test_get_is_method_not_allowed(server):
    response = httpx.get(server.base_url, headers=full_headers("test-token"))

    assert response.status_code == 405


def test_get_is_method_not_allowed_without_a_token(server):
    response = httpx.get(server.base_url)

    assert response.status_code == 405


def test_delete_is_method_not_allowed(server):
    response = httpx.request("DELETE", server.base_url, headers=full_headers("test-token"))

    assert response.status_code == 405


def test_post_without_protocol_version_header_is_rejected(server):
    headers = full_headers("test-token")
    del headers["MCP-Protocol-Version"]

    response = httpx.post(server.base_url, json=rpc_body(), headers=headers)

    assert response.status_code == 400
    assert "error" in response.json()


def test_post_without_mcp_method_header_is_rejected(server):
    headers = full_headers("test-token")
    del headers["Mcp-Method"]

    response = httpx.post(server.base_url, json=rpc_body(), headers=headers)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == -32020


def test_post_without_mcp_name_header_is_rejected(server):
    headers = full_headers("test-token")
    del headers["Mcp-Name"]

    response = httpx.post(server.base_url, json=rpc_body(), headers=headers)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == -32020
