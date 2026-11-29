"""Probe the access matrix: what each agent identity can actually do, as enforced by PostgreSQL.

Every cell is a real MCP call made under that agent's identity. Write probes send a row that
violates a CHECK constraint, so the probe never writes anything: a role WITH the privilege gets
"rejected by the database" (the row), a role WITHOUT it gets "DENIED BY DATABASE" (the privilege).
No LLM involved.
"""

from __future__ import annotations

from dataclasses import dataclass

import httpx

from govagents.identity import Identity
from govagents.mcp_client import McpError, McpHttpClient

REQ = "DG-142"


@dataclass(frozen=True)
class Probe:
    label: str
    tool: str
    args: dict


PROBES = [
    Probe("read the governance registry", "query_registry",
          {"sql": "SELECT count(*) AS n FROM governance.onboarding_requests"}),
    Probe("read raw CRM rows", "query_registry", {"sql": "SELECT * FROM crm.customers LIMIT 1"}),
    Probe("profile data (aggregates only)", "profile_object", {"schema": "crm", "table": "customers"}),
    Probe("run a data-quality check", "run_dq_check",
          {"schema": "crm", "table": "customers", "column": "email", "check_type": "not_null"}),
    Probe("list grants on a table", "list_grants", {"schema": "crm", "table": "customers"}),
    Probe("write the column catalog", "append_registry", {"table": "column_catalog", "records": [
        {"request_id": REQ, "object_name": "probe", "column_name": "probe", "classification": "__probe__"}]}),
    Probe("write a DQ result", "append_registry", {"table": "dq_results", "records": [
        {"request_id": "__no_such_request__", "rule_id": "probe"}]}),
    Probe("file a privacy (DPO) verdict", "append_registry", {"table": "dpo_reviews", "records": [
        {"request_id": REQ, "verdict": "__probe__"}]}),
    Probe("record the final decision", "append_registry", {"table": "onboarding_decisions", "records": [
        {"request_id": REQ, "decision": "__probe__"}]}),
]

ALLOWED, DENIED, UNCLEAR = "yes", "no", "?"


def classify(text: str, is_error: bool) -> str:
    if not is_error:
        return ALLOWED
    if text.startswith("DENIED BY DATABASE"):
        return DENIED
    if "Rejected by the database" in text:
        return ALLOWED  # privilege present; the probe row itself was rejected, nothing written
    return UNCLEAR


def run_probe(url: str, identity: Identity, agents: list[str]) -> tuple[list[str], list[list[str]], list[str]]:
    """Returns (columns, rows, notes). The extra column ``(unknown)`` is an agent id with no DB role."""
    http = httpx.Client(timeout=30.0)
    columns = agents + ["(unknown)"]
    clients = {a: McpHttpClient(url, headers=lambda a=a: identity.headers_for(a), http=http) for a in agents}
    clients["(unknown)"] = McpHttpClient(url, headers=lambda: identity.headers_for("intruder"), http=http)
    rows = []
    for p in PROBES:
        cells = []
        for a in columns:
            try:
                out = clients[a].call_tool(p.tool, p.args)
                cells.append(classify(out.text, out.is_error))
            except McpError:
                cells.append(UNCLEAR)
        rows.append([p.label] + cells)

    notes = []
    unauth = McpHttpClient(url, headers=dict, http=http)
    try:
        unauth.list_tools()
        notes.append("no credentials: ACCEPTED (unexpected!)")
    except McpError as exc:
        notes.append(f"no credentials: refused — {exc}")
    if identity.mode == "jwt" and agents:
        first, other = agents[0], agents[-1]
        forged = McpHttpClient(url, headers=lambda: {**identity.headers_for(first), "X-Agent-Id": other}, http=http)
        out = forged.call_tool("whoami", {})
        role = next((ln.split(":", 1)[1].strip() for ln in out.text.splitlines() if ln.startswith("Database role")), "?")
        notes.append(f"{first}'s token + forged header 'X-Agent-Id: {other}': runs as {role} (the header is ignored)")
    http.close()
    return columns, rows, notes


def render(columns: list[str], rows: list[list[str]], *, markdown: bool = False) -> str:
    if markdown:
        mark = {ALLOWED: "✅", DENIED: "❌", UNCLEAR: "?"}
        head = "| action | " + " | ".join(f"`{c}`" for c in columns) + " |"
        rule = "|---|" + "|".join(":-:" for _ in columns) + "|"
        body = ["| " + r[0] + " | " + " | ".join(mark[c] for c in r[1:]) + " |" for r in rows]
        return "\n".join([head, rule, *body])
    width = max(len(r[0]) for r in rows) + 2
    head = "".ljust(width) + "".join(c[:10].center(11) for c in columns)
    body = [r[0].ljust(width) + "".join(c.center(11) for c in r[1:]) for r in rows]
    return "\n".join([head, *body])
