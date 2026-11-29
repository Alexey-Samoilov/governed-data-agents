# Security model

The question this project answers: *what stops an agent that is wrong, confused or manipulated?*
Not the prompt. Every control below is enforced by code or by the database, and each layer works
without trusting the others.

## Trust boundaries

```
untrusted                       │ trusted to name agents            │ authority
──────────────────────────────  │ ───────────────────────────────── │ ───────────────────────────
model output (tool calls, text) │ govagents: config, policy,        │ PostgreSQL: roles, GRANTs,
tool results, teammates' notes  │ approvals, identity               │ SECURITY DEFINER functions
server tool annotations         │ pg-governance-mcp: auth, SET ROLE │
```

The model never chooses its identity: the orchestrator attaches it from `team.yaml` (token mode) or
signs it per agent (JWT mode). The MCP server never decides permissions: it maps the caller to a
role and lets the database decide.

## Threats and controls

| threat | OWASP LLM Top 10 (2025) | controls |
|---|---|---|
| An agent does more than its job (writes another team member's records, runs checks it shouldn't) | LLM06 Excessive Agency | per-agent PostgreSQL role, least-privilege GRANTs, append-only registry (no UPDATE / DELETE); client allow-list per agent; the server's login is `NOINHERIT` and has no rights of its own |
| Raw personal data reaches the model or its logs | LLM02 Sensitive Information Disclosure | no USAGE on data schemas for any agent role; profiling and DQ only through SECURITY DEFINER functions returning aggregates (dates of birth only as a year range); server logs and the audit trail are metadata-only |
| Prompt injection through data (a value, a registry note, a teammate's report) | LLM01 Prompt Injection | tool output wrapped as data, forged markers stripped, system prompt forbids obeying data; servers marked `untrusted_output` taint the conversation and every later non-read call needs a human; even an obeyed injection runs under the agent's own role |
| An agent impersonates another | LLM06 | JWT mode: per-agent RS256 tokens verified against a JWKS (`iss`, `aud`, `exp`, `nbf`, `sub`), `X-Agent-Id` ignored; `none` / HS* algorithms rejected; an unknown agent maps to `agent_unknown`, which has no rights at all |
| A risky or irreversible action without a person | LLM06 | risk levels from local config (never from the server's annotations); `irreversible` always needs approval; per-agent `approval_for`; access policies can only be *proposed* (`status = 'proposed'` is a CHECK constraint) — a human applies them (`db/apply_approved_mart.sql`) |
| SQL injection through `query_registry` | — | one statement, `SELECT`/`WITH` only, wrapped as a subquery with a row limit, `READ ONLY` transaction, `statement_timeout`, and the role cannot touch anything outside `governance` anyway |
| Runaway loops and cost | LLM10 Unbounded Consumption | `max_tool_calls` per agent, then one final turn with tools disabled; tool results capped twice (MCP client and runtime); agents start with fresh context instead of a growing shared transcript |
| Browser-based attacks on a local server (DNS rebinding) | — | `Origin` must be explicitly allowed (`PGMCP_ALLOWED_ORIGINS`), compose binds the port to 127.0.0.1 |
| Secrets leaking into model context or logs | LLM02 | tool output redacted (private keys, JWTs, `sk-…`, AWS / GitHub / Slack tokens, `password=`…); audit rows never hold arguments or results; the server logs agent / tool / outcome only; provider errors never echo the API key |

## What is out of scope

- An attacker with the orchestrator's credentials in token mode can name any agent — use JWT mode
  with an IdP when the orchestrator is not fully trusted.
- The database superuser and the `data_owner` role are trusted.
- Aggregates can still leak information about small groups (no differential privacy).
