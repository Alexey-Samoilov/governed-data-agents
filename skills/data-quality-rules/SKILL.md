---
name: data-quality-rules
description: Choosing DQ dimensions, check types, thresholds and actions (warn vs stop_load), and recording rules and measured results.
applies_to: [dq]
---
# Data-quality rules that a pipeline can enforce

## One rule per (column, dimension)

| dimension | question | run_dq_check type |
|---|---|---|
| validity | is the value well-formed? | `regex`, `allowed_values`, `min_value`, `not_future`, `age_between` |
| uniqueness | is each entity there once? | `unique` (key), `duplicate_combo` (same person twice: name + e-mail + phone) |
| consistency | do related fields agree? | `required_if_true` (e.g. consent date required when consent = true) |
| completeness | is a required value present? | `not_null` |
| timeliness | is the data fresh enough for the SLA? | `max_age_hours` on the last-modified column |

Useful patterns: e-mail `^[^@\s]+@[^@\s]+\.[a-z]{2,}$`; E.164 phone `^\+[1-9]\d{7,14}$`.

## Thresholds and actions

- `threshold_pct` is the share of violating rows you can live with. Keys, consent and freshness
  get `0`; contact formats usually tolerate a little (e.g. `0.5`).
- `action = stop_load` when loading bad rows would break the purpose or the law (duplicates of a
  key, consent without a date, stale data). Otherwise `warn`.

## Recording

1. Write all rules to `governance.dq_rules` first (`rule_id` like `DQ-01`).
2. Run every check, then write `governance.dq_results` with the numbers **exactly as returned**:
   `total_rows`, `violations`, `violation_pct`, and `passed = violation_pct <= threshold_pct`.
3. Never round, estimate or "fix" a number. If a check fails to run, record nothing for it and
   say so in your report.
