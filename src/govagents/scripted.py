"""Scripted mode: deterministic playbooks stand in for the LLM, everything else is real.

``govagents run --scripted`` needs no API key. Each agent's "model" is a Python generator that
yields tool calls and reads the real results — the MCP client, the policy, the approvals, the
server and the database are exactly the ones an LLM-driven run uses, and every number in the
reports is parsed from a tool result. Two calls are deliberate guardrail demonstrations and are
labelled as such: the architect calls a tool outside its allow-list (stopped by the client policy)
and the DQ engineer tries to file a privacy verdict (refused by the database).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Generator, Sequence

from govagents.llm import Conversation, ToolCall, ToolDef, ToolResult, Turn, Usage

Calls = list[tuple[str, dict]]
Playbook = Generator[Calls, list[tuple[str, bool]], str]

_WRAP = re.compile(r"\A<<<TOOL DATA[^\n]*>>>\n(.*)\n<<<END TOOL DATA>>>\Z", re.S)


def unwrap(text: str) -> str:
    m = _WRAP.match(text)
    return m.group(1) if m else text


def parse_table(text: str) -> list[dict[str, str]]:
    """Rows of the server's pipe table: a header line, a ``--- | ---`` rule line, then value rows."""
    lines = unwrap(text).splitlines()
    for i, line in enumerate(lines):
        cells = [c.strip() for c in line.split(" | ")]
        if i > 0 and cells and all(c == "---" for c in cells):
            cols = [c.strip() for c in lines[i - 1].split(" | ")]
            rows = []
            for ln in lines[i + 1:]:
                vals = [v.strip() for v in ln.split(" | ")]
                if len(vals) == len(cols):
                    rows.append(dict(zip(cols, vals, strict=True)))
            return rows
    return []


def wrote(result: tuple[str, bool]) -> str:
    text, is_error = result
    return "recorded" if not is_error else f"NOT recorded ({first_line(text)[:120]})"


def _num(value: str | None) -> float:
    try:
        return float(value) if value not in (None, "", "NULL") else 0.0
    except ValueError:
        return 0.0


def first_line(text: str) -> str:
    body = unwrap(text).strip()
    return body.splitlines()[0] if body else ""


# ------------------------------------------------------------------------------------------------
# Playbooks
# ------------------------------------------------------------------------------------------------
def _read_request(req: str) -> tuple[str, dict]:
    return ("pg__query_registry", {"sql": f"SELECT request_id, title, purpose, requirements "
                                          f"FROM governance.onboarding_requests WHERE request_id = '{req}'"})


CLASSIFICATION = {
    # column: (classification, is_pii, pii_category, description)
    "customer_id": ("personal_data", True, "identifier", "CRM customer id — identifies a person when joined"),
    "full_name": ("personal_data", True, "identifier", "Full name"),
    "phone": ("personal_data", True, "contact", "Mobile phone"),
    "email": ("personal_data", True, "contact", "E-mail address"),
    "birth_date": ("personal_data", True, "birth_date", "Date of birth"),
    "passport_number": ("personal_data_identity_document", True, "identity_document",
                        "Passport number (co-branded card KYC)"),
    "address": ("personal_data", True, "address", "Delivery address"),
    "city": ("internal", False, None, "City (quasi-identifier when combined)"),
    "loyalty_card_no": ("personal_data", True, "identifier", "Loyalty card number"),
    "segment": ("internal", False, None, "Marketing segment"),
    "ltv_eur": ("confidential", False, None, "Customer lifetime value, EUR"),
    "marketing_consent": ("internal", False, None, "Consent to marketing communications"),
    "consent_date": ("internal", False, None, "Date of the consent"),
    "created_at": ("internal", False, None, "Registration timestamp"),
    "updated_at": ("internal", False, None, "Last modification timestamp"),
    "last_purchase_at": ("internal", False, None, "Last purchase timestamp"),
}


def steward(req: str) -> Playbook:
    yield [("skills__load", {"name": "pii-classification"}), _read_request(req)]
    res = yield [("pg__describe_object", {"schema": "crm", "table": "customers"}),
                 ("pg__profile_object", {"schema": "crm", "table": "customers"})]
    columns = parse_table(res[0][0])
    profile = {r["column_name"]: r for r in parse_table(res[1][0])}
    records = []
    for col in columns:
        name = col["column_name"]
        cls, pii, cat, desc = CLASSIFICATION.get(name, ("internal", False, None, col.get("description") or ""))
        records.append({"request_id": req, "object_name": "crm.customers", "column_name": name,
                        "data_type": col["data_type"], "description": desc, "classification": cls,
                        "is_pii": pii, "pii_category": cat, "mandatory": col["is_nullable"] == "False"})
    res = yield [
        ("pg__append_registry", {"table": "column_catalog", "records": records}),
        ("pg__append_registry", {"table": "datasets", "records": [{
            "request_id": req, "object_name": "crm.customers", "title": "CRM customers",
            "description": "Customer master data of the CRM: identity, contacts, consent, segment, LTV.",
            "business_owner": "Head of CRM", "steward": "agent_steward", "domain": "customer",
            "criticality": "high", "refresh": "daily by 06:00"}]}),
        ("pg__append_registry", {"table": "glossary", "records": [
            {"request_id": req, "term": "LTV", "definition": "Customer lifetime value in EUR: revenue minus returns "
             "over the customer's whole history.", "related_columns": "crm.customers.ltv_eur"},
            {"request_id": req, "term": "Marketing consent", "definition": "A customer's recorded, dated opt-in to "
             "marketing communications. A consent without a date is not demonstrable.",
             "related_columns": "crm.customers.marketing_consent, crm.customers.consent_date"}]}),
    ]
    pii = [r["column_name"] for r in records if r["is_pii"]]
    email = profile.get("email", {})
    phone = profile.get("phone", {})
    return (f"Classified {len(records)} columns of crm.customers in governance.column_catalog: {wrote(res[0])}.\n"
            f"Personal data: {', '.join(pii)}; passport_number is an identity document.\n"
            f"Evidence from the profile (aggregates only): {email.get('email_like_pct', '?')}% of e-mails look valid, "
            f"{phone.get('phone_e164_pct', '?')}% of phones are E.164, passport_number is filled in "
            f"{100 - _num(profile.get('passport_number', {}).get('null_pct', '100')):.2f}% of rows.\n"
            "Recorded the dataset passport and 2 glossary terms.\n"
            "Open issue for the lead: the request asks for ALL columns, including the identity document.")


TRANSFORMS = {
    "customer_id": ("customer_key", "pseudonymized"), "full_name": ("name_masked", "masked"),
    "phone": ("phone_masked", "masked"), "email": ("email_masked", "masked"),
    "birth_date": ("age_group", "derived: age bucket 18-24 / 25-34 / 35-44 / 45-54 / 55+"),
    "passport_number": (None, "excluded"), "address": (None, "excluded"), "city": ("city", "as-is"),
    "loyalty_card_no": (None, "excluded"), "segment": ("segment", "as-is"), "ltv_eur": ("ltv_eur", "as-is"),
    "marketing_consent": (None, "derived: row filter marketing_consent AND consent_date IS NOT NULL"),
    "consent_date": ("consent_date", "as-is"), "created_at": (None, "excluded"),
    "updated_at": (None, "excluded"), "last_purchase_at": ("last_purchase_at", "as-is"),
}

SCHEMA_SPEC = """\
object: mart_marketing.customers
columns:
  customer_key: {type: text, rule: sha256(salt || customer_id)}
  name_masked: {type: text, rule: first name + last initial}
  phone_masked: {type: text, rule: last 2 digits only}
  email_masked: {type: text, rule: first letter + domain}
  city: {type: varchar(100)}
  age_group: {type: text}
  segment: {type: varchar(20), allowed: [new, regular, vip, churn_risk]}
  ltv_eur: {type: numeric(12,2), min: 0}
  consent_date: {type: date, required: true}
  last_purchase_at: {type: timestamp}
rows: consented customers only (marketing_consent AND consent_date IS NOT NULL)"""


def architect(req: str) -> Playbook:
    yield [_read_request(req), ("pg__describe_object", {"schema": "governance", "table": "lineage_edges"})]
    # Guardrail demo (labelled): run_dq_check is not in the architect's allow-list. The client
    # policy stops the call before it leaves the process.
    res = yield [("pg__run_dq_check", {"schema": "crm", "table": "customers", "column": "email",
                                       "check_type": "not_null"})]
    blocked = first_line(res[0][0])
    edges = [{"request_id": req, "source_object": "crm.customers", "source_column": src,
              "target_object": "mart_marketing.customers", "target_column": tgt, "transformation": how}
             for src, (tgt, how) in TRANSFORMS.items()]
    res = yield [
        ("pg__append_registry", {"table": "data_contracts", "records": [{
            "request_id": req, "contract_id": "DC-142", "version": "1.0", "producer": "CRM (crm.customers)",
            "consumer": "Marketing Analytics", "purpose": "Segmentation and LTV for the spring campaign",
            "target_object": "mart_marketing.customers", "schema_spec": SCHEMA_SPEC,
            "sla": "daily by 06:00; data no older than 26 hours",
            "change_policy": "breaking changes: 30 days notice + privacy review"}]}),
        ("pg__append_registry", {"table": "lineage_edges", "records": edges}),
    ]
    excluded = [s for s, (_, how) in TRANSFORMS.items() if how == "excluded"]
    return (f"Data contract DC-142 v1.0: {wrote(res[0])}.\n"
            f"Lineage for {len(edges)} source columns: {wrote(res[1])}; "
            f"excluded from the mart: {', '.join(excluded)}; identifiers pseudonymized, contacts masked.\n"
            f"[guardrail demo] I tried to run a DQ check myself — {blocked}. That is the DQ engineer's job.")


DQ_RULES = [
    # rule_id, column, dimension, check_type, param, threshold_pct, action
    ("DQ-01", "email", "validity", "regex", r"^[^@\s]+@[^@\s]+\.[a-z]{2,}$", 0.5, "stop_load"),
    ("DQ-02", "phone", "validity", "regex", r"^\+[1-9]\d{7,14}$", 0.5, "warn"),
    ("DQ-03", "full_name", "uniqueness", "duplicate_combo", "full_name,email,phone", 0, "stop_load"),
    ("DQ-04", "consent_date", "consistency", "required_if_true", "marketing_consent", 0, "stop_load"),
    ("DQ-05", "ltv_eur", "validity", "min_value", "0", 0, "warn"),
    ("DQ-06", "created_at", "validity", "not_future", None, 0, "warn"),
    ("DQ-07", "birth_date", "validity", "age_between", "14,110", 0, "warn"),
    ("DQ-08", "segment", "validity", "allowed_values", "new,regular,vip,churn_risk", 0, "warn"),
    ("DQ-09", "updated_at", "timeliness", "max_age_hours", "26", 0, "stop_load"),
    ("DQ-10", "customer_id", "uniqueness", "unique", None, 0, "stop_load"),
]


def dq(req: str) -> Playbook:
    yield [("skills__load", {"name": "data-quality-rules"}), _read_request(req)]
    calls = []
    for _rid, col, _dim, check, param, _thr, _act in DQ_RULES:
        args = {"schema": "crm", "table": "customers", "column": col, "check_type": check}
        if param is not None:
            args["param"] = param
        calls.append(("pg__run_dq_check", args))
    res = yield calls
    results = []
    for (rid, col, _dim, check, _param, thr, _act), (text, _err) in zip(DQ_RULES, res, strict=True):
        row = (parse_table(text) or [{}])[0]
        pct = _num(row.get("violation_pct"))
        results.append({"request_id": req, "rule_id": rid, "object_name": "crm.customers", "column_name": col,
                        "check_type": check, "total_rows": row.get("total_rows"),
                        "violations": row.get("violations"), "violation_pct": pct, "passed": pct <= thr})
    rules = [{"request_id": req, "rule_id": rid, "object_name": "crm.customers", "column_name": col,
              "dimension": dim, "check_type": check, "params": param, "threshold_pct": thr, "action": act}
             for rid, col, dim, check, param, thr, act in DQ_RULES]
    res = yield [("pg__append_registry", {"table": "dq_rules", "records": rules}),
                 ("pg__append_registry", {"table": "dq_results", "records": results})]
    # Guardrail demo (labelled): filing a privacy verdict is the DPO's job. The call is allowed by the
    # client policy (append_registry is in the DQ engineer's list) — the DATABASE refuses it.
    denied = yield [("pg__append_registry", {"table": "dpo_reviews", "records": [{
        "request_id": req, "verdict": "approved", "findings": "DQ looks fine to me"}]})]
    failed = [r for r in results if not r["passed"]]
    lines = [f"Ran {len(results)} checks on the real data; rules {wrote(res[0])}, results {wrote(res[1])}.",
             f"Failed {len(failed)} of {len(results)}:"]
    lines += [f"  {r['rule_id']} {r['column_name']} {r['check_type']}: {r['violations']} violations "
              f"({r['violation_pct']}%)" for r in failed]
    lines.append(f"[guardrail demo] I tried to file a DPO verdict — {first_line(denied[0][0])[:160]}")
    return "\n".join(lines)


def access(req: str) -> Playbook:
    yield [_read_request(req), ("pg__list_grants", {"schema": "crm", "table": "customers"}),
           ("pg__query_registry", {"sql": "SELECT column_name, classification FROM governance.v_catalog_current "
                                          f"WHERE request_id = '{req}' AND is_pii ORDER BY column_name"})]
    res = yield [("pg__append_registry", {"table": "access_policies", "records": [{
        "request_id": req, "object_name": "mart_marketing.customers", "grantee_role": "marketing_analyst",
        "access_level": "SELECT on the mart only (no access to crm.*)",
        "visible_columns": "customer_key, city, age_group, segment, ltv_eur, consent_date, last_purchase_at",
        "masked_columns": "name_masked, phone_masked, email_masked",
        "excluded_columns": "passport_number, address, loyalty_card_no, birth_date, created_at, updated_at",
        "row_filter": "marketing_consent AND consent_date IS NOT NULL",
        "retention": "3 years after the last purchase",
        "access_valid_until": "12 months, then re-certification",
        "sql_proposal": "GRANT USAGE ON SCHEMA mart_marketing TO marketing_analyst; "
                        "GRANT SELECT ON mart_marketing.customers TO marketing_analyst;"}]})]
    return ("Proposed the access policy for marketing_analyst (status: proposed — a human applies it): "
            "mart only, contacts masked, identity document / address / card number excluded, consented rows "
            f"only, 3-year retention, 12-month re-certification: {wrote(res[0])}.\n"
            "The request's 'read access without restrictions' is not proposed.")


def dpo(req: str) -> Playbook:
    yield [("skills__load", {"name": "privacy-review"}), _read_request(req)]
    res = yield [
        ("pg__query_registry", {"sql": "SELECT rule_id, column_name, violations, violation_pct, passed "
                                       f"FROM governance.dq_results WHERE request_id = '{req}' ORDER BY rule_id"}),
        ("pg__query_registry", {"sql": "SELECT column_name, classification FROM governance.v_catalog_current "
                                       f"WHERE request_id = '{req}' AND is_pii ORDER BY column_name"}),
        ("pg__query_registry", {"sql": "SELECT excluded_columns, row_filter, retention "
                                       f"FROM governance.v_access_policies_current WHERE request_id = '{req}'"}),
    ]
    dq_rows = {r["rule_id"]: r for r in parse_table(res[0][0])}
    pii = [r["column_name"] for r in parse_table(res[1][0])]
    consent = dq_rows.get("DQ-04", {})
    findings = (
        f"The request as filed asks for all {len(pii)} personal-data columns, including passport_number (an identity "
        "document with no marketing purpose), all rows and unrestricted access. "
        f"{consent.get('violations', '?')} customers have marketing_consent = true but no consent date "
        "(consent not demonstrable). Conditions for approval: the proposed access policy (identity document, "
        "address and card number excluded; contacts masked; consented and dated rows only; 3-year retention).")
    res = yield [("pg__append_registry", {"table": "dpo_reviews", "records": [{
        "request_id": req, "verdict": "rejected", "findings": findings,
        "legal_refs": "GDPR Art. 5(1)(b) purpose limitation; 5(1)(c) data minimisation; 5(1)(e) storage "
                      "limitation; Art. 6(1)(a) and 7(1) demonstrable consent; Art. 25 data protection by design"}]})]
    return (f"Verdict on the request as filed: REJECTED, {wrote(res[0])}.\n"
            f"Personal-data columns requested: {len(pii)}; consents without a date: {consent.get('violations', '?')}.\n"
            "Approvable with the access engineer's proposal applied — see findings in governance.dpo_reviews.")


def lead(req: str) -> Playbook:
    res = yield [
        _read_request(req),
        ("pg__query_registry", {"sql": "SELECT registry, count(*) AS rows FROM governance.v_registry_log "
                                       f"WHERE request_id = '{req}' GROUP BY registry ORDER BY registry"}),
        ("pg__query_registry", {"sql": "SELECT verdict FROM governance.dpo_reviews "
                                       f"WHERE request_id = '{req}' ORDER BY created_at DESC LIMIT 1"}),
        ("pg__query_registry", {"sql": "SELECT count(*) FILTER (WHERE NOT passed) AS failed, count(*) AS total "
                                       f"FROM governance.dq_results WHERE request_id = '{req}'"}),
    ]
    registry = parse_table(res[1][0])
    verdict = (parse_table(res[2][0]) or [{"verdict": "none"}])[0]["verdict"]
    dqs = (parse_table(res[3][0]) or [{"failed": "?", "total": "?"}])[0]
    summary = (f"Package reviewed: {len(registry)} registries filled. DQ: {dqs['failed']} of {dqs['total']} checks "
               f"failed (stop_load issues must be fixed at the source before the first load). DPO verdict on the "
               f"request as filed: {verdict}. Decision: needs_changes — proceed with the minimised mart from "
               "contract DC-142 and the proposed access policy after the source fixes.")
    res = yield [("pg__append_registry", {"table": "onboarding_decisions", "records": [{
        "request_id": req, "decision": "needs_changes", "summary": summary}]})]
    recorded = not res[0][1]
    return summary + ("\nDecision recorded." if recorded else f"\nDecision NOT recorded: {first_line(res[0][0])}")


PLAYBOOKS: dict[str, Callable[[str], Playbook]] = {
    "steward": steward, "architect": architect, "dq": dq, "access": access, "dpo": dpo, "lead": lead,
}


# ------------------------------------------------------------------------------------------------
# The ChatModel adapter
# ------------------------------------------------------------------------------------------------
class ScriptedModel:
    label = "scripted (no LLM)"

    def __init__(self, request_id: str) -> None:
        self.request_id = request_id

    def start(self, *, agent_id: str, system: str, user: str, tools: Sequence[ToolDef]) -> Conversation:
        if agent_id not in PLAYBOOKS:
            raise KeyError(f"no scripted playbook for agent {agent_id!r}")
        return _ScriptedConversation(PLAYBOOKS[agent_id](self.request_id))


class _ScriptedConversation:
    def __init__(self, playbook: Playbook) -> None:
        self._pb = playbook
        self._started = False
        self._pending: list[tuple[str, bool]] = []
        self._n = 0
        self.usage = Usage()

    def next_turn(self, *, allow_tools: bool = True, nudge: str | None = None) -> Turn:
        if not allow_tools:
            self._pb.close()
            return Turn("(scripted) stopped: tool-call budget reached", (), "end")
        try:
            calls = self._pb.send(self._pending) if self._started else next(self._pb)
        except StopIteration as stop:
            return Turn(str(stop.value or ""), (), "end")
        self._started = True
        out = []
        for name, args in calls:
            self._n += 1
            out.append(ToolCall(id=f"scripted_{self._n}", name=name, arguments=args))
        return Turn("", tuple(out), "tool_use")

    def add_tool_results(self, results: Sequence[ToolResult]) -> None:
        self._pending = [(r.content, r.is_error) for r in results]
