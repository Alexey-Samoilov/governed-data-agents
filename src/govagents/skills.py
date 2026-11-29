"""Skills: packs of instructions an agent loads only when it needs them (progressive disclosure).

A skill is ``skills/<name>/SKILL.md`` — YAML frontmatter (``name``, ``description``, optional
``applies_to``: agent ids) followed by the instructions. The agent's system prompt carries only a
one-line catalog entry per skill; the full text is fetched on demand through the local
``skills__load`` tool. Prompts stay small, and the transcript shows exactly which guidance an agent
used. A skill is guidance, never a privilege: it grants no tool and no access.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from govagents.team import AgentConfig

MAX_SKILL_CHARS = 12000
_FRONTMATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?(.*)\Z", re.S)


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    applies_to: tuple[str, ...]
    body: str


def parse_skill(text: str, *, fallback_name: str) -> Skill:
    m = _FRONTMATTER.match(text)
    meta, body = ({}, text) if m is None else (yaml.safe_load(m.group(1)) or {}, m.group(2))
    return Skill(
        name=str(meta.get("name") or fallback_name),
        description=" ".join(str(meta.get("description") or "").split()),
        applies_to=tuple(str(x) for x in meta.get("applies_to") or ()),
        body=body.strip()[:MAX_SKILL_CHARS],
    )


def load_skills(directory: str | Path) -> dict[str, Skill]:
    root = Path(directory)
    out: dict[str, Skill] = {}
    if not root.is_dir():
        return out
    for path in sorted(root.glob("*/SKILL.md")):
        skill = parse_skill(path.read_text(encoding="utf-8"), fallback_name=path.parent.name)
        out[skill.name] = skill
    return out


def skills_for(agent: AgentConfig, skills: dict[str, Skill]) -> list[Skill]:
    """The skills in this agent's catalog: its explicit list, else every skill that applies to it."""
    if agent.skills:
        return [skills[n] for n in agent.skills if n in skills]
    return [s for s in skills.values() if not s.applies_to or agent.id in s.applies_to]


def catalog_block(available: list[Skill]) -> str:
    if not available:
        return ""
    lines = [f"- {s.name}: {s.description}" for s in available]
    return ("Skills you can load with the skills__load tool (load the relevant one BEFORE doing that kind "
            "of work; it costs one call):\n" + "\n".join(lines))


SKILL_TOOL_SCHEMA = {
    "type": "object",
    "properties": {"name": {"type": "string", "description": "Skill name from your catalog"}},
    "required": ["name"],
}
