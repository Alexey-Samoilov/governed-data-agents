"""The client against a hand-written server that answers in SSE and expires its session."""

import json

import httpx
import pytest

from govagents.mcp_client import McpError, McpHttpClient, cap_text, render_result


class FakeServer:
    """Session-ful server: SSE replies, and it forgets the session once (-> 404)."""

    def __init__(self):
        self.sessions = set()
        self.expire_next = False
        self.inits = 0
        self.calls = 0
        self.seen_versions = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        msg = json.loads(request.content)
        sid = request.headers.get("Mcp-Session-Id")
        self.seen_versions.append(request.headers.get("MCP-Protocol-Version"))
        if msg.get("method") == "initialize":
            self.inits += 1
            new = f"s{self.inits}"
            self.sessions.add(new)
            return self._sse(msg["id"], {"protocolVersion": "2025-06-18", "serverInfo": {"name": "fake"}},
                             {"Mcp-Session-Id": new})
        if sid not in self.sessions:
            return httpx.Response(404)
        if "id" not in msg:
            return httpx.Response(202)
        if self.expire_next:
            self.expire_next = False
            self.sessions.discard(sid)
            return httpx.Response(404)
        if msg["method"] == "tools/list":
            cursor = msg["params"].get("cursor")
            page = {"tools": [{"name": "b"}]} if cursor else {"tools": [{"name": "a"}], "nextCursor": "p2"}
            return self._sse(msg["id"], page)
        if msg["method"] == "tools/call":
            self.calls += 1
            return self._sse(msg["id"], {"content": [{"type": "text", "text": "x" * 50}], "isError": False})
        return self._sse(msg["id"], None, error={"code": -32601, "message": "nope"})

    @staticmethod
    def _sse(rpc_id, result, headers=None, error=None):
        other = json.dumps({"jsonrpc": "2.0", "method": "notifications/progress", "params": {}})
        reply = {"jsonrpc": "2.0", "id": rpc_id, **({"error": error} if error else {"result": result})}
        body = f"event: message\ndata: {other}\n\nevent: message\ndata: {json.dumps(reply)}\n\n"
        return httpx.Response(200, text=body, headers={"Content-Type": "text/event-stream", **(headers or {})})


@pytest.fixture()
def server():
    return FakeServer()


def client_for(server, **kw):
    return McpHttpClient("http://fake/mcp", http=httpx.Client(transport=httpx.MockTransport(server)), **kw)


def test_handshake_sse_and_pagination(server):
    c = client_for(server)
    assert [t.name for t in c.list_tools()] == ["a", "b"]
    assert c.protocol_version == "2025-06-18"
    assert server.seen_versions[0] is None and server.seen_versions[-1] == "2025-06-18"


def test_expired_session_reinitializes_once_and_never_double_executes(server):
    c = client_for(server)
    c.list_tools()
    server.expire_next = True
    out = c.call_tool("t", {})
    assert server.inits == 2 and server.calls == 1 and not out.is_error


def test_result_is_capped_with_a_marker(server):
    out = client_for(server, result_chars=10).call_tool("t", {})
    assert out.text.startswith("x" * 10) and "truncated by the client: 40 more characters" in out.text


def test_jsonrpc_error_raises(server):
    c = client_for(server)
    c.list_tools()
    with pytest.raises(McpError, match="-32601"):
        c._request("resources/list")


def test_render_result_variants():
    assert render_result({"content": [{"type": "image", "data": "..."}]}).text == "[image content omitted]"
    assert render_result({"content": [], "structuredContent": {"a": 1}}).text == '{"a": 1}'
    assert render_result({"content": [{"type": "text", "text": "e"}], "isError": True}).is_error
    assert cap_text("abc", 0) == "abc"
