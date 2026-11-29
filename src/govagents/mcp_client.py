"""A small MCP client for the Streamable HTTP transport (JSON-RPC 2.0 over POST), on httpx.

What it does:

* ``initialize`` -> ``notifications/initialized`` handshake, offering the latest protocol revision
  and accepting whatever revision the server answers with;
* keeps the ``Mcp-Session-Id`` a server may assign and sends it back; a ``404`` on a request that
  carried a session means the session expired -> ONE re-initialize, then the request is repeated;
* sends ``MCP-Protocol-Version`` on every request after the handshake;
* reads a response either as ``application/json`` or as an SSE stream (``text/event-stream``),
  picking the JSON-RPC response whose ``id`` matches the request;
* ``tools/list`` with pagination, ``tools/call`` rendered to text with an explicit size cap.

Auth is per client: ``headers`` (e.g. ``Authorization`` + ``X-Agent-Id``) are produced by a callable
so a short-lived token can be refreshed. One client per (server, agent) — identities are never mixed
inside one session. Header values are never logged.
"""

from __future__ import annotations

import itertools
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx

LATEST_PROTOCOL_VERSION = "2025-11-25"
CLIENT_INFO = {"name": "govagents", "version": "0.1.0"}
DEFAULT_RESULT_CHARS = 8000
TRUNCATION_MARKER = "\n[... truncated by the client: {dropped} more characters ...]"


class McpError(RuntimeError):
    """A transport or protocol failure (not a tool error — those come back as ``is_error``)."""


@dataclass(frozen=True)
class McpTool:
    name: str
    description: str
    input_schema: dict
    annotations: dict


@dataclass(frozen=True)
class ToolOutput:
    text: str
    is_error: bool


def cap_text(text: str, limit: int) -> str:
    """Cut ``text`` to ``limit`` characters with an explicit marker (``limit <= 0`` disables)."""
    if limit <= 0 or len(text) <= limit:
        return text
    return text[:limit] + TRUNCATION_MARKER.format(dropped=len(text) - limit)


def render_result(result: dict, *, limit: int = DEFAULT_RESULT_CHARS) -> ToolOutput:
    """A ``tools/call`` result as plain text for a model: text blocks joined, other blocks named."""
    parts: list[str] = []
    for block in result.get("content") or []:
        kind = block.get("type")
        if kind == "text":
            parts.append(str(block.get("text", "")))
        elif kind == "resource" and isinstance(block.get("resource"), dict) and "text" in block["resource"]:
            parts.append(str(block["resource"]["text"]))
        else:
            parts.append(f"[{kind or 'unknown'} content omitted]")
    if not parts and result.get("structuredContent") is not None:
        parts.append(json.dumps(result["structuredContent"], ensure_ascii=False))
    return ToolOutput(cap_text("\n".join(parts), limit), bool(result.get("isError")))


def _parse_sse(body: str, rpc_id: int) -> dict | None:
    """The JSON-RPC message with ``id == rpc_id`` from an SSE body (``data:`` lines per event)."""
    data_lines: list[str] = []
    for line in body.splitlines() + [""]:
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
        elif line == "" and data_lines:
            try:
                msg = json.loads("\n".join(data_lines))
            except ValueError:
                msg = None
            data_lines = []
            if isinstance(msg, dict) and msg.get("id") == rpc_id:
                return msg
    return None


class _SessionExpired(McpError):
    pass


class McpHttpClient:
    """One logical MCP connection to one server, on behalf of one caller."""

    def __init__(
        self,
        url: str,
        *,
        headers: Callable[[], dict[str, str]] = dict,
        http: httpx.Client | None = None,
        timeout: float = 60.0,
        result_chars: int = DEFAULT_RESULT_CHARS,
    ) -> None:
        self.url = url
        self._headers = headers
        self._http = http or httpx.Client(timeout=timeout)
        self._owns_http = http is None
        self._ids = itertools.count(1)
        self._session_id: str | None = None
        self._initialized = False
        self.protocol_version: str | None = None
        self.server_info: dict = {}
        self.instructions: str = ""
        self.result_chars = result_chars

    # -- transport -------------------------------------------------------------------------
    def _post(self, payload: dict, *, expect_reply: bool) -> dict | None:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **self._headers(),
        }
        if self.protocol_version:
            headers["MCP-Protocol-Version"] = self.protocol_version
        sent_session = self._session_id
        if sent_session:
            headers["Mcp-Session-Id"] = sent_session
        try:
            resp = self._http.post(self.url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise McpError(f"transport error: {type(exc).__name__}") from None
        if resp.status_code == 404 and sent_session:
            raise _SessionExpired("session expired")
        if resp.status_code == 401:
            raise McpError("unauthorized (401): check the token / agent identity")
        if resp.status_code == 403:
            raise McpError("forbidden (403)")
        if not expect_reply:
            if resp.status_code not in (200, 202, 204):
                raise McpError(f"notification refused: HTTP {resp.status_code}")
            return None
        if resp.status_code != 200:
            raise McpError(f"HTTP {resp.status_code}")
        if "Mcp-Session-Id" in resp.headers:
            self._session_id = resp.headers["Mcp-Session-Id"]
        ctype = resp.headers.get("Content-Type", "")
        if ctype.startswith("text/event-stream"):
            msg = _parse_sse(resp.text, payload["id"])
        else:
            try:
                msg = resp.json()
            except ValueError:
                msg = None
        if not isinstance(msg, dict):
            raise McpError("no JSON-RPC response in the reply")
        if "error" in msg:
            err = msg["error"] or {}
            raise McpError(f"JSON-RPC error {err.get('code')}: {err.get('message')}")
        result = msg.get("result")
        if not isinstance(result, dict):
            raise McpError("JSON-RPC response without a result")
        return result

    def _request(self, method: str, params: dict | None = None) -> dict:
        self._ensure_initialized()
        payload = {"jsonrpc": "2.0", "id": next(self._ids), "method": method, "params": params or {}}
        try:
            return self._post(payload, expect_reply=True)
        except _SessionExpired:
            # The server forgot our session: re-initialize ONCE and repeat. A 404 means the request
            # was not processed, so a tools/call is never executed twice.
            self._session_id = None
            self._initialized = False
            self.protocol_version = None
            self._ensure_initialized()
            payload["id"] = next(self._ids)
            return self._post(payload, expect_reply=True)

    def _ensure_initialized(self) -> None:
        if self._initialized:
            return
        result = self._post(
            {"jsonrpc": "2.0", "id": next(self._ids), "method": "initialize", "params": {
                "protocolVersion": LATEST_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": CLIENT_INFO,
            }},
            expect_reply=True,
        )
        self.protocol_version = str(result.get("protocolVersion") or LATEST_PROTOCOL_VERSION)
        self.server_info = result.get("serverInfo") or {}
        self.instructions = str(result.get("instructions") or "")
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, expect_reply=False)
        self._initialized = True

    # -- API -------------------------------------------------------------------------------
    def list_tools(self) -> list[McpTool]:
        tools: list[McpTool] = []
        cursor: str | None = None
        for _ in range(50):  # pagination guard
            result = self._request("tools/list", {"cursor": cursor} if cursor else {})
            for t in result.get("tools") or []:
                tools.append(McpTool(
                    name=str(t.get("name")),
                    description=str(t.get("description") or ""),
                    input_schema=t.get("inputSchema") or {"type": "object", "properties": {}},
                    annotations=t.get("annotations") or {},
                ))
            cursor = result.get("nextCursor")
            if not cursor:
                break
        return tools

    def call_tool(self, name: str, arguments: dict[str, Any]) -> ToolOutput:
        result = self._request("tools/call", {"name": name, "arguments": arguments})
        return render_result(result, limit=self.result_chars)

    def close(self) -> None:
        if self._owns_http:
            self._http.close()
