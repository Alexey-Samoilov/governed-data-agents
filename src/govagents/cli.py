"""govagents — run the team, probe the access matrix, list tools, make dev keys."""

from __future__ import annotations

import argparse
import os
import sys
import textwrap

from govagents.approval import CliApprover, StaticApprover
from govagents.identity import generate_dev_keys, identity_from_env
from govagents.llm import LlmSettings, ModelError, build_model
from govagents.mcp_client import McpError, McpHttpClient
from govagents.policy import ToolPolicy
from govagents.probe import render, run_probe
from govagents.runner import TeamRunner
from govagents.scripted import ScriptedModel
from govagents.team import ConfigError, load_team

_TTY = sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def _c(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _TTY else text


MARKS = {
    "ok": _c("32", "  ✓"), "approved_ok": _c("32", "  ✓"), "tool_error": _c("33", "  !"),
    "denied_policy": _c("35", "  ⛔"), "denied_database": _c("31", "  ⛔"), "declined": _c("33", "  ✋"),
    "failed": _c("31", "  ✗"),
}
LABELS = {"denied_policy": "denied by client policy", "denied_database": "denied by the database",
          "declined": "declined by a human", "failed": "failed", "tool_error": "tool error"}


def printer(agent: str, kind: str, tool: str, detail: str) -> None:
    if kind == "agent":
        print("\n" + _c("1", f"── {agent} · {tool} ".ljust(78, "─")))
        return
    if kind == "report":
        print(_c("2", "  report:"))
        print(textwrap.indent(detail.strip() or "(empty)", "    "))
        return
    label = LABELS.get(kind, "")
    line = f"{MARKS.get(kind, '  ·')} {tool:<26} {(label + ': ') if label else ''}{detail}"
    print(line[:220])


def cmd_run(args: argparse.Namespace) -> int:
    team = load_team(args.team)
    if args.scripted:
        model = ScriptedModel(team.request_id)
    else:
        try:
            model = build_model(LlmSettings.from_env())
        except ModelError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    approvals = args.approvals or ("ask" if sys.stdin.isatty() else "deny")
    approver = CliApprover() if approvals == "ask" else StaticApprover(approvals == "approve")
    identity = identity_from_env()
    print(_c("1", f"governed-data-agents · team '{team.name}' · request {team.request_id}"))
    print(f"model: {model.label} · identity: {identity.mode} · approvals: {approvals} · "
          f"budget: {team.max_tool_calls} tool calls per agent")
    runner = TeamRunner(team, model=model, identity=identity, approver=approver, runs_dir=args.runs_dir,
                        printer=printer)
    result = runner.run()
    print("\n" + _c("1", "── registry after the run ".ljust(78, "─")))
    print(textwrap.indent(result.registry_log.strip(), "  "))
    print(f"\nreport: {result.run_dir / 'report.md'}   audit: {result.run_dir / 'audit.jsonl'}")
    if result.usage.calls:
        print(f"tokens: {result.usage.input_tokens} in / {result.usage.output_tokens} out "
              f"({result.usage.calls} model calls)")
    return 0


def cmd_probe(args: argparse.Namespace) -> int:
    team = load_team(args.team)
    url = team.servers["pg"].url
    identity = identity_from_env()
    columns, rows, notes = run_probe(url, identity, [a.id for a in team.agents])
    print(f"Access matrix enforced by PostgreSQL, observed through MCP ({identity.mode} identity):\n")
    print(render(columns, rows, markdown=args.markdown))
    print()
    for n in notes:
        print(f"- {n}")
    return 0


def cmd_tools(args: argparse.Namespace) -> int:
    team = load_team(args.team)
    identity = identity_from_env()
    policy = ToolPolicy(team)
    for name, cfg in team.servers.items():
        client = McpHttpClient(cfg.url, headers=lambda: identity.headers_for(team.agents[0].id))
        tools = client.list_tools()
        print(f"server '{name}' — {client.server_info.get('name')} {client.server_info.get('version')} "
              f"(protocol {client.protocol_version})\n")
        for t in tools:
            risk = policy.risk(name, t.name)
            hint = "read-only" if t.annotations.get("readOnlyHint") else "writes"
            who = [a.id for a in team.agents if policy.allowed(a, name, t.name)]
            warn = "  ⚠ server hints read-only, local policy says otherwise" if (
                t.annotations.get("readOnlyHint") and risk != "read") else ""
            print(f"  {t.name:<18} risk={risk:<12} server-hint={hint:<10} agents={','.join(who)}{warn}")
        client.close()
    return 0


def cmd_keys(args: argparse.Namespace) -> int:
    pem, jwks = generate_dev_keys(args.out)
    print(f"wrote {pem} (private, keep it out of git) and {jwks} (public)")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="govagents", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("run", help="run the team on the request")
    p.add_argument("--team", default="team.yaml")
    p.add_argument("--scripted", action="store_true", help="deterministic playbooks instead of an LLM (no API key)")
    p.add_argument("--approvals", choices=["ask", "approve", "deny"],
                   help="how approval-gated calls are answered (default: ask on a terminal, deny otherwise)")
    p.add_argument("--runs-dir", default="runs")
    p.set_defaults(fn=cmd_run)
    p = sub.add_parser("probe", help="show what each agent identity may do, as enforced by the database")
    p.add_argument("--team", default="team.yaml")
    p.add_argument("--markdown", action="store_true")
    p.set_defaults(fn=cmd_probe)
    p = sub.add_parser("tools", help="list the server's tools with their local risk level and allowed agents")
    p.add_argument("--team", default="team.yaml")
    p.set_defaults(fn=cmd_tools)
    p = sub.add_parser("keys", help="generate a dev key pair for JWT mode")
    p.add_argument("--out", default="keys")
    p.set_defaults(fn=cmd_keys)
    args = parser.parse_args(argv)
    try:
        return args.fn(args)
    except (ConfigError, McpError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
