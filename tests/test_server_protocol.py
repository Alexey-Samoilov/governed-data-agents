"""The server's JSON-RPC dispatch and HTTP edge — no database (tool execution is injected)."""

import json
import threading
import urllib.error
import urllib.request

import pytest

from govagents.mcp_client import McpError, McpHttpClient
from pgmcp.server import LATEST_VERSION, Settings, dispatch, make_handler

TOKEN = "t" * 32


def fake_execute(name, args, agent):
    return f"ran {name} as {agent}", False


def call(msg, version=""):
    return dispatch(msg, agent="dq", requested_version=version, execute=fake_execute)


def test_initialize_echoes_a_supported_version_and_falls_back_to_latest():
    r = call({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}})
    assert r.body["result"]["protocolVersion"] == "2025-03-26"
    r = call({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2099-01-01"}})
    assert r.body["result"]["protocolVersion"] == LATEST_VERSION
    assert "instructions" in r.body["result"]


def test_unsupported_version_header_is_refused_before_anything_runs():
    r = call({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "whoami"}}, version="1999-01-01")
    assert r.status == 400 and r.body["error"]["code"] == -32600


def test_notification_is_accepted_without_a_body():
    r = call({"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert r.status == 202 and r.body is None


def test_unknown_tool_is_a_protocol_error_not_a_tool_result():
    r = call({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "drop_table", "arguments": {}}})
    assert r.body["error"]["code"] == -32602


def test_tool_call_returns_text_content_and_is_error():
    r = call({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "whoami", "arguments": {}}})
    assert r.body["result"] == {"content": [{"type": "text", "text": "ran whoami as dq"}], "isError": False}


def test_batches_and_bad_params_are_rejected():
    assert call([{"jsonrpc": "2.0", "id": 1, "method": "ping"}]).status == 400
    r = call({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "whoami", "arguments": [1]}})
    assert r.body["error"]["code"] == -32602
    assert call({"jsonrpc": "2.0", "id": 6, "method": "resources/list"}).body["error"]["code"] == -32601


def test_tools_carry_annotations():
    tools = call({"jsonrpc": "2.0", "id": 7, "method": "tools/list"}).body["result"]["tools"]
    by_name = {t["name"]: t for t in tools}
    assert by_name["append_registry"]["annotations"]["readOnlyHint"] is False
    assert all(t["annotations"]["readOnlyHint"] for n, t in by_name.items() if n != "append_registry")


@pytest.fixture()
def http_server():
    from http.server import ThreadingHTTPServer

    settings = Settings(dsn="unused", port=0, host="127.0.0.1", token=TOKEN,
                        allowed_origins=frozenset({"http://localhost:6274"}))
    handler = make_handler(settings, verify=lambda h: {}, execute=fake_execute)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def post(url, body, headers=None):
    req = urllib.request.Request(url + "/mcp", data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def test_http_edge(http_server):
    ok = {"Authorization": f"Bearer {TOKEN}"}
    ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    assert post(http_server, ping)[0] == 401                                       # no token
    assert post(http_server, ping, {"Authorization": "Bearer wrong"})[0] == 401
    assert post(http_server, ping, {**ok, "Origin": "http://evil.example"})[0] == 403
    assert post(http_server, ping, {**ok, "Origin": "http://localhost:6274"})[0] == 200
    assert post(http_server, ping, ok)[0] == 200
    with pytest.raises(urllib.error.HTTPError) as exc:
        urllib.request.urlopen(http_server + "/mcp")
    assert exc.value.code == 405


def test_round_trip_with_our_client(http_server):
    client = McpHttpClient(http_server + "/mcp", headers=lambda: {"Authorization": f"Bearer {TOKEN}",
                                                                  "X-Agent-Id": "steward"})
    assert {t.name for t in client.list_tools()} >= {"whoami", "append_registry"}
    assert client.protocol_version == LATEST_VERSION
    out = client.call_tool("whoami", {})
    assert out.text == "ran whoami as steward" and not out.is_error
    bad = McpHttpClient(http_server + "/mcp", headers=lambda: {"Authorization": "Bearer nope"})
    with pytest.raises(McpError, match="401"):
        bad.list_tools()


def test_settings_problems():
    assert Settings(dsn="", token="short").problems()  # missing dsn, short token
    assert Settings(dsn="x", auth="jwt").problems()    # jwt without jwks / issuer
    assert not Settings(dsn="x", token=TOKEN).problems()
