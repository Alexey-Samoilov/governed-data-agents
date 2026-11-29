"""MCP server over Streamable HTTP (JSON-RPC 2.0), stdlib ``http.server`` only.

Endpoint: ``POST /mcp``. The server is stateless — it issues no ``Mcp-Session-Id`` and keeps no
per-client state, so every request stands on its own (and scales horizontally). ``GET /mcp`` answers
``405``: there is no server-initiated SSE stream. ``GET /health`` is a liveness probe.

Protocol revisions: 2025-11-25, 2025-06-18 and 2025-03-26. ``initialize`` returns the client's
revision when supported, otherwise the latest; a request whose ``MCP-Protocol-Version`` header names
an unsupported revision is refused with ``400``.

Hardening: a browser ``Origin`` that is not explicitly allowed gets ``403`` (DNS-rebinding defence),
bodies over 1 MiB get ``413``, and an unauthenticated request never reaches a tool (``401``).
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from pgmcp import __version__
from pgmcp.auth import JwksKeyResolver, resolve_agent, verify_agent_jwt
from pgmcp.tools import TOOL_NAMES, TOOLS, call_tool, run_as_role

LOG = logging.getLogger("pgmcp")

SUPPORTED_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
LATEST_VERSION = SUPPORTED_VERSIONS[0]
VERSION_HEADER = "MCP-Protocol-Version"
MAX_BODY = 1 << 20

DEFAULT_AGENT_ROLES = {
    "lead": "agent_lead",
    "steward": "agent_steward",
    "architect": "agent_architect",
    "dq": "agent_dq",
    "access": "agent_access",
    "dpo": "agent_dpo",
}

INSTRUCTIONS = (
    "Governed access to the Meridian Retail database. Every call runs under YOUR OWN database role: "
    "the database enforces what you may read and write, and refuses the rest ('DENIED BY DATABASE'). "
    "Raw customer rows are never returned — profile_object and run_dq_check give aggregates. "
    "The governance registry is append-only: write your findings with append_registry, read them "
    "back with query_registry."
)


@dataclass(frozen=True)
class Settings:
    dsn: str
    port: int = 8765
    host: str = "0.0.0.0"
    auth: str = "token"
    token: str = ""
    jwks_url: str = ""
    jwks_file: str = ""
    issuer: str = ""
    audience: str = "pg-governance-mcp"
    agent_roles: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_AGENT_ROLES))
    allowed_origins: frozenset[str] = frozenset()

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Settings:
        env = dict(os.environ if env is None else env)
        roles = json.loads(env.get("PGMCP_AGENT_ROLES") or "{}") or dict(DEFAULT_AGENT_ROLES)
        origins = {o.strip() for o in (env.get("PGMCP_ALLOWED_ORIGINS") or "").split(",") if o.strip()}
        return cls(
            dsn=env.get("PGMCP_DSN", ""),
            port=int(env.get("PGMCP_PORT") or 8765),
            host=env.get("PGMCP_HOST") or "0.0.0.0",
            auth=(env.get("PGMCP_AUTH") or "token").strip().lower(),
            token=env.get("PGMCP_TOKEN", ""),
            jwks_url=env.get("PGMCP_JWKS_URL", ""),
            jwks_file=env.get("PGMCP_JWKS_FILE", ""),
            issuer=env.get("PGMCP_ISSUER", ""),
            audience=env.get("PGMCP_AUDIENCE") or "pg-governance-mcp",
            agent_roles=roles,
            allowed_origins=frozenset(origins),
        )

    def problems(self) -> list[str]:
        out = []
        if not self.dsn:
            out.append("PGMCP_DSN is required")
        if self.auth not in ("token", "jwt"):
            out.append("PGMCP_AUTH must be 'token' or 'jwt'")
        if self.auth == "token" and len(self.token) < 16:
            out.append("PGMCP_TOKEN (at least 16 characters) is required in token mode")
        if self.auth == "jwt" and not ((self.jwks_url or self.jwks_file) and self.issuer):
            out.append("PGMCP_JWKS_URL or PGMCP_JWKS_FILE, and PGMCP_ISSUER, are required in jwt mode")
        return out


@dataclass(frozen=True)
class Reply:
    status: int
    body: dict | None = None
    headers: dict[str, str] = field(default_factory=dict)


def _error(rpc_id: Any, code: int, message: str, status: int = 200, headers: dict | None = None) -> Reply:
    return Reply(status, {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": code, "message": message}},
                 headers or {})


def dispatch(
    msg: Any,
    *,
    agent: str,
    requested_version: str,
    execute: Callable[[str, dict, str], tuple[str, bool]],
) -> Reply:
    """Handle one JSON-RPC message from an authenticated caller (pure; tool execution injected)."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        # JSON-RPC batches were removed from MCP in 2025-06-18; this server never accepted them.
        return _error(None, -32600, "invalid request (single JSON-RPC 2.0 object expected)", 400)
    if requested_version and requested_version not in SUPPORTED_VERSIONS:
        return _error(msg.get("id"), -32600, "unsupported protocol version", 400)
    echo = {VERSION_HEADER: requested_version} if requested_version else {}
    method, rpc_id = msg.get("method"), msg.get("id")
    params = msg.get("params") or {}
    if not isinstance(params, dict):
        return _error(rpc_id, -32602, "params must be an object", 200, echo)

    if "id" not in msg:  # a notification (e.g. notifications/initialized): accepted, no body
        return Reply(202, None, echo)
    if method == "initialize":
        offered = params.get("protocolVersion")
        version = offered if offered in SUPPORTED_VERSIONS else LATEST_VERSION
        return Reply(200, {"jsonrpc": "2.0", "id": rpc_id, "result": {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "pg-governance-mcp", "title": "Postgres Governance MCP", "version": __version__},
            "instructions": INSTRUCTIONS,
        }}, {VERSION_HEADER: version})
    if method == "ping":
        return Reply(200, {"jsonrpc": "2.0", "id": rpc_id, "result": {}}, echo)
    if method == "tools/list":
        return Reply(200, {"jsonrpc": "2.0", "id": rpc_id, "result": {"tools": TOOLS}}, echo)
    if method == "tools/call":
        name = str(params.get("name") or "")
        if name not in TOOL_NAMES:
            return _error(rpc_id, -32602, f"unknown tool: {name}", 200, echo)
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            return _error(rpc_id, -32602, "arguments must be an object", 200, echo)
        text, is_error = execute(name, args, agent)
        return Reply(200, {"jsonrpc": "2.0", "id": rpc_id, "result": {
            "content": [{"type": "text", "text": text}], "isError": is_error}}, echo)
    return _error(rpc_id, -32601, "method not found", 200, echo)


def make_handler(settings: Settings, *, verify: Callable[[str], dict],
                 execute: Callable[[str, dict, str], tuple[str, bool]]) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = f"pg-governance-mcp/{__version__}"
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):  # the access log is replaced by metadata-only LOG lines
            pass

        def _send(self, reply: Reply) -> None:
            payload = b"" if reply.body is None else json.dumps(reply.body, ensure_ascii=False).encode()
            self.send_response(reply.status)
            if reply.body is not None:
                self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            for k, v in reply.headers.items():
                self.send_header(k, v)
            self.end_headers()
            if payload:
                self.wfile.write(payload)

        def _origin_ok(self) -> bool:
            origin = self.headers.get("Origin")
            return origin is None or origin in settings.allowed_origins

        def do_GET(self) -> None:
            if self.path == "/health":
                self._send(Reply(200, {"status": "ok"}))
            elif self.path.rstrip("/") == "/mcp":
                self._send(Reply(405, {"error": "no server-initiated stream; use POST"}, {"Allow": "POST"}))
            else:
                self._send(Reply(404, {"error": "not found"}))

        def do_DELETE(self) -> None:
            self._send(Reply(405, {"error": "stateless server: no session to delete"}, {"Allow": "POST"}))

        def do_POST(self) -> None:
            if self.path.rstrip("/") != "/mcp":
                self._send(Reply(404, {"error": "not found"}))
                return
            if not self._origin_ok():
                LOG.info("outcome=forbidden_origin")
                self._send(Reply(403, {"error": "origin not allowed"}))
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if length < 0 or length > MAX_BODY:
                self._send(Reply(413, {"error": "body too large"}, {"Connection": "close"}))
                self.close_connection = True
                return
            raw = self.rfile.read(length) if length else b""
            agent = resolve_agent(self.headers, mode=settings.auth, token=settings.token, verify=verify)
            if agent is None:
                self._send(Reply(401, {"error": "unauthorized"}, {"WWW-Authenticate": 'Bearer realm="pg-governance-mcp"'}))
                return
            try:
                msg = json.loads(raw or b"{}")
            except ValueError:
                self._send(_error(None, -32700, "parse error", 400))
                return
            requested = (self.headers.get(VERSION_HEADER) or "").strip()
            self._send(dispatch(msg, agent=agent, requested_version=requested, execute=execute))

    return Handler


def build_server(settings: Settings) -> ThreadingHTTPServer:
    if settings.auth == "jwt":
        resolver = JwksKeyResolver(url=settings.jwks_url, path=settings.jwks_file if not settings.jwks_url else "")

        def verify(auth_header: str) -> dict:
            return verify_agent_jwt(auth_header, key_resolver=resolver, issuer=settings.issuer,
                                    audience=settings.audience, now=time.time())
    else:
        def verify(auth_header: str) -> dict:  # never used in token mode
            raise AssertionError("jwt verification in token mode")

    def execute(name: str, args: dict, agent: str) -> tuple[str, bool]:
        return call_tool(name, args, agent, agent_roles=settings.agent_roles,
                         run=lambda role, fn: run_as_role(settings.dsn, role, fn))

    handler = make_handler(settings, verify=verify, execute=execute)
    return ThreadingHTTPServer((settings.host, settings.port), handler)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    settings = Settings.from_env()
    problems = settings.problems()
    if problems:
        raise SystemExit("configuration error: " + "; ".join(problems))
    server = build_server(settings)
    LOG.info("listening on %s:%d auth=%s agents=%d", settings.host, settings.port, settings.auth,
             len(settings.agent_roles))
    server.serve_forever()
