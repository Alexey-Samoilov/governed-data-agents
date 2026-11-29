"""End-to-end against the running stack (`make up`). Skipped when the server is not reachable.

    PGMCP_URL=http://127.0.0.1:8765/mcp PGMCP_TOKEN=... pytest -m integration
"""

import os

import httpx
import pytest

from govagents.approval import StaticApprover
from govagents.identity import TokenIdentity
from govagents.probe import ALLOWED, DENIED, run_probe
from govagents.runner import TeamRunner
from govagents.scripted import ScriptedModel
from govagents.team import load_team

URL = os.environ.get("PGMCP_URL", "http://127.0.0.1:8765/mcp")
TOKEN = os.environ.get("PGMCP_TOKEN", "")


def _reachable() -> bool:
    try:
        return bool(TOKEN) and httpx.get(URL.rsplit("/mcp", 1)[0] + "/health", timeout=2).status_code == 200
    except httpx.HTTPError:
        return False


pytestmark = [pytest.mark.integration,
              pytest.mark.skipif(not _reachable(), reason="stack not running (make up) or PGMCP_TOKEN unset")]

AGENTS = ["steward", "architect", "dq", "access", "dpo", "lead"]
# The GRANTs in db/03_governance.sql, as seen through MCP.
EXPECTED = {
    "read the governance registry": [ALLOWED] * 6 + [DENIED],
    "read raw CRM rows": [DENIED] * 7,
    "profile data (aggregates only)": [ALLOWED, ALLOWED, ALLOWED, DENIED, ALLOWED, DENIED, DENIED],
    "run a data-quality check": [DENIED, DENIED, ALLOWED, DENIED, DENIED, DENIED, DENIED],
    "list grants on a table": [DENIED, DENIED, DENIED, ALLOWED, ALLOWED, ALLOWED, DENIED],
    "write the column catalog": [ALLOWED] + [DENIED] * 6,
    "write a DQ result": [DENIED, DENIED, ALLOWED] + [DENIED] * 4,
    "file a privacy (DPO) verdict": [DENIED] * 4 + [ALLOWED, DENIED, DENIED],
    "record the final decision": [DENIED] * 5 + [ALLOWED, DENIED],
}


def test_access_matrix_is_enforced_by_the_database():
    _, rows, notes = run_probe(URL, TokenIdentity(TOKEN), AGENTS)
    assert {r[0]: r[1:] for r in rows} == EXPECTED
    assert notes[0].startswith("no credentials: refused")


def test_scripted_team_run(tmp_path, monkeypatch):
    monkeypatch.setenv("PGMCP_URL", URL)
    team = load_team("team.yaml")
    result = TeamRunner(team, model=ScriptedModel(team.request_id), identity=TokenIdentity(TOKEN),
                        approver=StaticApprover(False), runs_dir=tmp_path).run()
    outcomes = {o.agent_id: [c.outcome for c in o.calls] for o in result.outcomes}
    assert "denied_policy" in outcomes["architect"]     # client-side allow-list
    assert "denied_database" in outcomes["dq"]          # server-side GRANTs
    assert outcomes["lead"][-1] == "declined"           # the human said no
    assert all(o.stop == "end" for o in result.outcomes)
    assert "agent_dq" in result.registry_log and (result.run_dir / "report.md").exists()
