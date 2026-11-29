"""One deterministic decision per tool call, made BEFORE the call leaves the process.

Layers, in order (the first ``deny`` wins; otherwise the first ``require_approval``; else ``allow``):

1. **server** — the tool belongs to a server the team configured;
2. **allowlist** — the agent's ``tools`` patterns cover ``server/tool`` (a model that calls a tool it
   was never shown is denied here, before any network call);
3. **risk** — ``irreversible`` tools always need a human;
4. **agent** — the agent's own ``approval_for`` (e.g. the lead's final decision is a ``write`` a
   person signs off);
5. **taint** — once the conversation holds output from an ``untrusted_output`` server, every
   non-read call needs a human (prompt-injection containment).

Risk comes from the team config, never from the server's tool annotations: annotations are hints
written by the server, and a policy must not relax because a server says a tool is harmless. An
unlisted tool is ``write``.

This layer is the CLIENT side of defence in depth. The server side is the database itself: even a
call this policy allows runs under the agent's own role and can still be refused there.
"""

from __future__ import annotations

from dataclasses import dataclass
from fnmatch import fnmatchcase

from govagents.team import AgentConfig, TeamConfig

ALLOW, DENY, APPROVAL = "allow", "deny", "require_approval"


@dataclass(frozen=True)
class Decision:
    outcome: str
    layer: str
    reason: str
    risk: str = "write"


class ToolPolicy:
    def __init__(self, team: TeamConfig) -> None:
        self.team = team

    def risk(self, server: str, tool: str) -> str:
        cfg = self.team.servers.get(server)
        return (cfg.tool_risk.get(tool) if cfg else None) or "write"

    def allowed(self, agent: AgentConfig, server: str, tool: str) -> bool:
        target = f"{server}/{tool}"
        return any(fnmatchcase(target, pattern) for pattern in agent.tools)

    def decide(self, agent: AgentConfig, server: str, tool: str, *, tainted: bool = False) -> Decision:
        if server not in self.team.servers:
            return Decision(DENY, "server", f"unknown server '{server}'")
        risk = self.risk(server, tool)
        if not self.allowed(agent, server, tool):
            return Decision(DENY, "allowlist", f"{server}/{tool} is not in {agent.id}'s tool list", risk)
        if risk == "irreversible":
            return Decision(APPROVAL, "risk", f"{server}/{tool} is irreversible", risk)
        if risk in agent.approval_for:
            return Decision(APPROVAL, "agent", f"{agent.id} needs approval for '{risk}' actions", risk)
        if tainted and risk != "read":
            return Decision(APPROVAL, "taint", "the context holds untrusted tool output", risk)
        return Decision(ALLOW, "all", "", risk)
