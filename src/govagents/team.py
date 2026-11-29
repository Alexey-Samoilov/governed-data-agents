"""Team configuration (``team.yaml``): servers, agents, tool lists, risk levels, approvals.

``${VAR}`` and ``${VAR:-default}`` in the YAML are replaced from the environment before parsing.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import yaml

RISKS = ("read", "write", "irreversible")
_ENV_REF = re.compile(r"\$\{([A-Z0-9_]+)(?::-([^}]*))?\}")
_AGENT_ID = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class ServerConfig:
    name: str
    url: str
    #: Tool -> risk. A tool missing here is treated as "write" (conservative default).
    tool_risk: dict[str, str] = field(default_factory=dict)
    #: When true, a result from this server taints the conversation (external, possibly hostile text):
    #: from then on every non-read call needs a human's approval.
    untrusted_output: bool = False


@dataclass(frozen=True)
class AgentConfig:
    id: str
    title: str
    brief: str
    #: Allowed tools as "server/tool" patterns ("pg/*", "pg/profile_object").
    tools: tuple[str, ...]
    #: Risk levels that need a human's approval for this agent (e.g. ["write"]).
    approval_for: tuple[str, ...] = ()
    #: Skills listed in this agent's catalog (empty = every skill whose applies_to matches).
    skills: tuple[str, ...] = ()


@dataclass(frozen=True)
class TeamConfig:
    name: str
    request_id: str
    servers: dict[str, ServerConfig]
    agents: tuple[AgentConfig, ...]
    max_tool_calls: int = 20
    handoff_chars: int = 1500
    skills_dir: str = "skills"

    def agent(self, agent_id: str) -> AgentConfig:
        for a in self.agents:
            if a.id == agent_id:
                return a
        raise KeyError(agent_id)


def interpolate(text: str, env: Mapping[str, str]) -> str:
    return _ENV_REF.sub(lambda m: env.get(m.group(1)) or (m.group(2) or ""), text)


def load_team(path: str | Path, env: Mapping[str, str] | None = None) -> TeamConfig:
    env = os.environ if env is None else env
    raw = yaml.safe_load(interpolate(Path(path).read_text(encoding="utf-8"), env)) or {}
    return parse_team(raw)


def parse_team(raw: dict) -> TeamConfig:
    servers: dict[str, ServerConfig] = {}
    for name, s in (raw.get("servers") or {}).items():
        risks = {str(k): str(v) for k, v in (s.get("tool_risk") or {}).items()}
        bad = sorted({v for v in risks.values() if v not in RISKS})
        if bad:
            raise ConfigError(f"server {name}: unknown risk level(s) {bad}; use {RISKS}")
        if not s.get("url"):
            raise ConfigError(f"server {name}: url is required")
        servers[name] = ServerConfig(name=name, url=str(s["url"]), tool_risk=risks,
                                     untrusted_output=bool(s.get("untrusted_output", False)))
    agents = []
    for a in raw.get("agents") or []:
        aid = str(a.get("id") or "")
        if not _AGENT_ID.match(aid):
            raise ConfigError(f"invalid agent id {aid!r}")
        approval_for = tuple(str(x) for x in a.get("approval_for") or ())
        if any(x not in RISKS for x in approval_for):
            raise ConfigError(f"agent {aid}: approval_for must be a subset of {RISKS}")
        agents.append(AgentConfig(
            id=aid,
            title=str(a.get("title") or aid),
            brief=str(a.get("brief") or "").strip(),
            tools=tuple(str(x) for x in a.get("tools") or ()),
            approval_for=approval_for,
            skills=tuple(str(x) for x in a.get("skills") or ()),
        ))
    if not agents:
        raise ConfigError("the team has no agents")
    if len({a.id for a in agents}) != len(agents):
        raise ConfigError("agent ids must be unique")
    return TeamConfig(
        name=str(raw.get("name") or "team"),
        request_id=str(raw.get("request_id") or ""),
        servers=servers,
        agents=tuple(agents),
        max_tool_calls=int(raw.get("max_tool_calls") or 20),
        handoff_chars=int(raw.get("handoff_chars") or 1500),
        skills_dir=str(raw.get("skills_dir") or "skills"),
    )
