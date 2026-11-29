"""The eight tools the server exposes, and the code that runs each one under the caller's DB role.

Every call follows the same path (:func:`call_tool`):

1. the calling agent is mapped to its PostgreSQL role (unknown agent -> ``agent_unknown``, which
   has no rights at all);
2. a fresh transaction runs ``SET ROLE <role>`` — the server's own login (``mcp_gateway``) is
   NOINHERIT and can do nothing by itself;
3. the handler runs; whatever the role may not do, PostgreSQL refuses with ``42501`` and the
   refusal is returned to the model as a tool error ("denied by database").

Raw rows of the data schemas never leave the database: profiling and data-quality checks are
SECURITY DEFINER functions that return aggregates only, and agent roles have no USAGE on
``crm`` / ``staging`` / ``mart_marketing``. The registry (``governance.*``) is append-only.

Logs carry metadata only (tool, agent, role, outcome) — never SQL text, arguments or results.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import psycopg
from psycopg import errors, sql

LOG = logging.getLogger("pgmcp.tools")

MAX_ROWS = 100
MAX_INSERT_ROWS = 200
UNKNOWN_ROLE = "agent_unknown"
_IDENT = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")

_OBJ = {
    "schema": {"type": "string", "description": "Schema: crm | staging | mart_marketing | governance"},
    "table": {"type": "string", "description": "Table or view name"},
}

# MCP tool annotations are HINTS for the client (and untrusted by design — a client must not relax
# its own policy because a server says a tool is harmless). The authority is the database.
_READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "whoami",
        "title": "Who am I",
        "description": (
            "Your database role and the privileges the access matrix actually gives you. "
            "Call it only if you are unsure what you are allowed to do."
        ),
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": _READ_ONLY,
    },
    {
        "name": "list_objects",
        "title": "List tables and views",
        "description": "Tables and views in crm, staging, mart_marketing and governance, with row counts and descriptions.",
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": _READ_ONLY,
    },
    {
        "name": "describe_object",
        "title": "Describe a table",
        "description": "Columns of an object: names, types, nullability and comments (for governance.* the comments list the allowed values).",
        "inputSchema": {"type": "object", "properties": _OBJ, "required": ["schema", "table"]},
        "annotations": _READ_ONLY,
    },
    {
        "name": "profile_object",
        "title": "Profile a table (aggregates only)",
        "description": (
            "Profile of an object computed on the REAL data, aggregates only: row count, nulls, distinct values, "
            "lengths, and the share of values that look like an e-mail / an E.164 phone / a passport number. "
            "Text values are never returned."
        ),
        "inputSchema": {"type": "object", "properties": _OBJ, "required": ["schema", "table"]},
        "annotations": _READ_ONLY,
    },
    {
        "name": "run_dq_check",
        "title": "Run a data-quality check",
        "description": (
            "Data-quality check on the real data; returns the number of violations only. check_type: "
            "not_null | unique | regex (param = regular expression; a violation is a non-null value that does NOT match) | "
            "allowed_values (param = 'a,b,c') | min_value (param = number) | not_future | age_between (param = '14,110') | "
            "required_if_true (column is required when the boolean column named in param is true) | "
            "duplicate_combo (param = 'col1,col2') | max_age_hours (freshness: param = hours)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **_OBJ,
                "column": {"type": "string"},
                "check_type": {"type": "string"},
                "param": {"type": "string", "description": "Check parameter, if the check needs one"},
            },
            "required": ["schema", "table", "column", "check_type"],
        },
        "annotations": _READ_ONLY,
    },
    {
        "name": "list_grants",
        "title": "List grants on a table",
        "description": "Privileges currently granted on an object: who can do what with it.",
        "inputSchema": {"type": "object", "properties": _OBJ, "required": ["schema", "table"]},
        "annotations": _READ_ONLY,
    },
    {
        "name": "query_registry",
        "title": "Query the governance registry",
        "description": (
            "Read-only: one SELECT against the governance.* registry (catalog, contracts, DQ, policies, privacy "
            "reviews, the v_registry_log journal, the v_access_matrix view). At most 100 rows."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"sql": {"type": "string", "description": "SELECT ... FROM governance.<object> ..."}},
            "required": ["sql"],
        },
        "annotations": _READ_ONLY,
    },
    {
        "name": "append_registry",
        "title": "Append rows to the governance registry",
        "description": (
            "Append rows to governance.<table> under your own identity (the database records the author). The "
            "registry is append-only, and each agent may write only to its own tables — the database refuses the "
            "rest. Use describe_object(schema='governance', table=...) for the columns and allowed values."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "table": {"type": "string", "description": "A table in the governance schema, e.g. column_catalog"},
                "records": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "Rows as objects {column: value}. Do not set id, created_by or created_at.",
                },
            },
            "required": ["table", "records"],
        },
        "annotations": {
            "readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False,
        },
    },
]

TOOL_NAMES = frozenset(t["name"] for t in TOOLS)


class ToolFailure(Exception):
    """Invalid arguments or a refused operation — reported to the model as a tool error."""


def _fmt(value: object) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, datetime):
        return value.isoformat(sep=" ", timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value.normalize(), "f") if value == value.to_integral() else str(value)
    return str(value)


def format_table(cols: list[str], rows: list[tuple]) -> str:
    """Rows as a compact pipe table (at most :data:`MAX_ROWS`, with an explicit overflow line)."""
    if not rows:
        return "(0 rows)"
    lines = [" | ".join(cols), " | ".join("---" for _ in cols)]
    lines += [" | ".join(_fmt(v).replace("\n", " ") for v in r) for r in rows[:MAX_ROWS]]
    if len(rows) > MAX_ROWS:
        lines.append(f"... {len(rows) - MAX_ROWS} more rows")
    return "\n".join(lines)


def _select(cur, query, params=()) -> str:
    cur.execute(query, params)
    return format_table([d.name for d in cur.description], cur.fetchall())


def _need(args: dict, *keys: str) -> list[str]:
    out = []
    for k in keys:
        v = args.get(k)
        if not isinstance(v, str) or not v.strip():
            raise ToolFailure(f"missing argument '{k}'")
        out.append(v.strip())
    return out


def tool_whoami(cur, args, agent):
    cur.execute("SELECT current_user")
    role = cur.fetchone()[0]
    cur.execute(
        """SELECT object_type, object_name,
                  concat_ws(', ', CASE WHEN can_select THEN 'SELECT' END, CASE WHEN can_insert THEN 'INSERT' END,
                            CASE WHEN can_update THEN 'UPDATE' END, CASE WHEN can_delete THEN 'DELETE' END,
                            CASE WHEN can_execute THEN 'EXECUTE' END) AS privileges
           FROM governance.v_access_matrix
           WHERE db_role = current_user AND (can_select OR can_insert OR can_update OR can_delete OR can_execute)
             AND object_name NOT LIKE '%\\_assert\\_object%'
           ORDER BY object_type DESC, object_name"""
    )
    rows = cur.fetchall()
    writes = [r[1] for r in rows if "INSERT" in r[2]]
    return (
        f"Agent: {agent or '(not named)'}\nDatabase role: {role}\n"
        f"May append to: {', '.join(writes) or 'nothing'}\n"
        "Raw rows of crm / staging / mart_marketing: no access (aggregates only, through functions).\n\n"
        + format_table(["type", "object", "privileges"], rows)
    )


def tool_list_objects(cur, args, agent):
    return _select(cur, "SELECT * FROM governance.list_objects()")


def tool_describe_object(cur, args, agent):
    schema, table = _need(args, "schema", "table")
    return _select(cur, "SELECT * FROM governance.describe_object(%s, %s)", (schema, table))


def tool_profile_object(cur, args, agent):
    schema, table = _need(args, "schema", "table")
    return _select(cur, "SELECT * FROM governance.profile_object(%s, %s)", (schema, table))


def tool_run_dq_check(cur, args, agent):
    schema, table, column, check = _need(args, "schema", "table", "column", "check_type")
    param = args.get("param")
    param = str(param) if param not in (None, "") else None
    return _select(cur, "SELECT * FROM governance.run_dq_check(%s, %s, %s, %s, %s)",
                   (schema, table, column, check, param))


def tool_list_grants(cur, args, agent):
    schema, table = _need(args, "schema", "table")
    return _select(cur, "SELECT * FROM governance.list_grants(%s, %s)", (schema, table))


def tool_query_registry(cur, args, agent):
    (query,) = _need(args, "sql")
    query = query.strip().rstrip(";").strip()
    if ";" in query or not re.match(r"(?is)^(select|with)\b", query):
        raise ToolFailure("exactly one SELECT (or WITH ... SELECT) statement without ';' is allowed")
    # Defense in depth: the transaction is read-only, and the role has no rights outside governance.
    cur.execute("SET TRANSACTION READ ONLY")
    cur.execute(sql.SQL("SELECT * FROM ({}) q LIMIT {}").format(sql.SQL(query), sql.Literal(MAX_ROWS + 1)))
    return format_table([d.name for d in cur.description], cur.fetchall())


def tool_append_registry(cur, args, agent):
    (table,) = _need(args, "table")
    table = table.removeprefix("governance.")
    if not _IDENT.match(table):
        raise ToolFailure("invalid table name")
    records = args.get("records")
    if isinstance(records, dict):
        records = [records]
    if not isinstance(records, list) or not records or not all(isinstance(r, dict) for r in records):
        raise ToolFailure("records must be a non-empty list of objects {column: value}")
    if len(records) > MAX_INSERT_ROWS:
        raise ToolFailure(f"at most {MAX_INSERT_ROWS} rows per call")
    cur.execute(
        "SELECT column_name, data_type FROM information_schema.columns "
        "WHERE table_schema = 'governance' AND table_name = %s",
        (table,),
    )
    types = dict(cur.fetchall())
    if not types:
        # Columns are invisible: either no such table, or no privilege at all. Let the database say
        # which (42P01 undefined table vs 42501 insufficient privilege) instead of guessing.
        cur.execute(sql.SQL("SELECT NULL FROM governance.{} WHERE false").format(sql.Identifier(table)))
        raise ToolFailure(f"table governance.{table} has no columns visible to your role")
    protected = ("id", "created_by", "created_at")
    for col in protected:
        types.pop(col, None)
    written, rejected = 0, []
    for i, rec in enumerate(records, start=1):
        unknown = [c for c in rec if c not in types and c not in protected]
        if unknown:
            rejected.append(f"#{i}: unknown columns {', '.join(unknown)}")
            continue
        cols = [c for c in rec if c in types]
        if not cols:
            rejected.append(f"#{i}: no column of the table")
            continue
        values = []
        for c in cols:
            v = rec[c]
            if isinstance(v, (dict, list)):
                v = json.dumps(v, ensure_ascii=False)
            values.append(None if v is None else str(v))
        stmt = sql.SQL("INSERT INTO governance.{} ({}) VALUES ({})").format(
            sql.Identifier(table),
            sql.SQL(", ").join(sql.Identifier(c) for c in cols),
            sql.SQL(", ").join(sql.SQL("CAST({} AS {})").format(sql.Placeholder(), sql.SQL(types[c])) for c in cols),
        )
        # Row by row under a savepoint: one bad row must not discard the good ones.
        cur.execute("SAVEPOINT row_insert")
        try:
            cur.execute(stmt, values)
            cur.execute("RELEASE SAVEPOINT row_insert")
            written += 1
        except errors.InsufficientPrivilege:
            raise  # a privilege denial is the matrix speaking — the whole call is refused
        except psycopg.Error as exc:
            cur.execute("ROLLBACK TO SAVEPOINT row_insert")
            rejected.append(f"#{i}: {exc.diag.message_primary}")
    cur.execute("SELECT current_user")
    who = cur.fetchone()[0]
    out = f"Wrote {written} of {len(records)} rows to governance.{table} (author recorded by the database: {who})"
    if rejected:
        out += "\nRejected by the database (fix them and resend only these):\n" + "\n".join(rejected[:30])
    if written == 0:
        raise ToolFailure(out)  # nothing was recorded — a failed call, not a success
    return out


HANDLERS: dict[str, Callable[[Any, dict, str], str]] = {
    "whoami": tool_whoami,
    "list_objects": tool_list_objects,
    "describe_object": tool_describe_object,
    "profile_object": tool_profile_object,
    "run_dq_check": tool_run_dq_check,
    "list_grants": tool_list_grants,
    "query_registry": tool_query_registry,
    "append_registry": tool_append_registry,
}


def run_as_role(dsn: str, role: str, fn: Callable[[Any], str], *, timeout: str = "20s") -> str:
    """Run ``fn(cursor)`` in one transaction under ``SET ROLE role`` (commit on success)."""
    with psycopg.connect(dsn, autocommit=False) as conn:
        with conn.cursor() as cur:
            cur.execute(sql.SQL("SET statement_timeout = {}").format(sql.Literal(timeout)))
            cur.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(role)))
            try:
                out = fn(cur)
                conn.commit()
                return out
            except Exception:
                conn.rollback()
                raise


def call_tool(
    name: str,
    args: dict,
    agent: str,
    *,
    agent_roles: dict[str, str],
    run: Callable[[str, Callable[[Any], str]], str],
) -> tuple[str, bool]:
    """Execute a known tool for ``agent``; returns ``(text, is_error)``.

    ``run(role, fn)`` executes ``fn(cursor)`` under that role (:func:`run_as_role` in production).
    The caller must check that ``name`` is a known tool first (an unknown tool is a protocol error).
    """
    role = agent_roles.get(agent, UNKNOWN_ROLE)
    handler = HANDLERS[name]
    try:
        text = run(role, lambda cur: handler(cur, args or {}, agent))
        LOG.info("tool=%s agent=%s role=%s outcome=ok", name, agent or "-", role)
        return text, False
    except errors.InsufficientPrivilege as exc:
        LOG.info("tool=%s agent=%s role=%s outcome=denied", name, agent or "-", role)
        return (f"DENIED BY DATABASE: role {role} has no privilege for this action "
                f"({exc.diag.message_primary}). This is the access matrix working as designed."), True
    except ToolFailure as exc:
        LOG.info("tool=%s agent=%s role=%s outcome=invalid", name, agent or "-", role)
        return f"Invalid call: {exc}", True
    except psycopg.Error as exc:
        LOG.info("tool=%s agent=%s role=%s outcome=db_error sqlstate=%s", name, agent or "-", role, exc.sqlstate)
        msg = exc.diag.message_primary if getattr(exc, "diag", None) else type(exc).__name__
        return f"Database error [{exc.sqlstate}]: {msg}", True
