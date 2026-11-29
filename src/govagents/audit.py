"""Audit trail: one JSON line per decision and call — metadata only.

Recorded: who (agent), what (server/tool), the policy decision and its layer, the outcome, timings,
token usage. Never recorded: tool arguments, tool results, prompts, model output, tokens or keys.
"""

from __future__ import annotations

import json
import time
from collections import Counter
from pathlib import Path


class AuditLog:
    def __init__(self, path: str | Path | None) -> None:
        self.path = Path(path) if path else None
        self.counts: Counter[str] = Counter()
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)

    def record(self, event: str, **fields) -> None:
        self.counts[event] += 1
        if fields.get("outcome"):
            self.counts[f"{event}:{fields['outcome']}"] += 1
        if self.path is None:
            return
        row = {"ts": round(time.time(), 3), "event": event, **fields}
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
