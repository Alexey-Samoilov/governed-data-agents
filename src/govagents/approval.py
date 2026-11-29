"""Human-in-the-loop: who answers when the policy says ``require_approval``."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class ApprovalRequest:
    agent_id: str
    server: str
    tool: str
    risk: str
    reason: str
    arguments: dict


class Approver(Protocol):
    def approve(self, request: ApprovalRequest) -> bool: ...


class StaticApprover:
    """Answers every request the same way (``--approvals approve`` / ``deny``; CI)."""

    def __init__(self, answer: bool) -> None:
        self.answer = answer

    def approve(self, request: ApprovalRequest) -> bool:
        return self.answer


class CliApprover:
    """Asks the person at the terminal. The arguments are shown in full (up to a cap) — the human
    approves what will actually be sent, not a summary written by the model."""

    def __init__(self, *, max_chars: int = 2500, stream=None) -> None:
        self.max_chars = max_chars
        self.stream = stream or sys.stdout

    def approve(self, request: ApprovalRequest) -> bool:
        args = json.dumps(request.arguments, ensure_ascii=False, indent=2)
        if len(args) > self.max_chars:
            args = args[: self.max_chars] + f"\n... ({len(args) - self.max_chars} more characters)"
        out = self.stream
        out.write("\n" + "=" * 78 + "\n")
        out.write(f" APPROVAL NEEDED  agent={request.agent_id}  tool={request.server}/{request.tool}"
                  f"  risk={request.risk}\n")
        out.write(f" why: {request.reason}\n")
        out.write("-" * 78 + "\n" + args + "\n" + "=" * 78 + "\n")
        out.flush()
        try:
            answer = input(" Approve this call? [y/N] ")
        except EOFError:
            answer = ""
        return answer.strip().lower() in ("y", "yes")
