---
name: privacy-review
description: Reviewing a data request under the GDPR — what to check, red flags, how to word a verdict and its conditions.
applies_to: [dpo, lead]
---
# Privacy review of a data request (GDPR)

Review the request **as filed**, using the team's registry entries as evidence (catalog, DQ
results, access proposal). Then say under which conditions it would be approvable.

## Checklist

| principle | article | what to check |
|---|---|---|
| purpose limitation | 5(1)(b) | is the stated purpose specific? does every requested column serve it? |
| data minimisation | 5(1)(c) | identity documents, full addresses, card numbers for marketing → not needed |
| lawful basis / consent | 6(1)(a), 7(1) | marketing needs consent you can **demonstrate**: a consent flag without a date is not demonstrable |
| storage limitation | 5(1)(e) | is there a retention period tied to the purpose? |
| privacy by design | 25 | masking / pseudonymisation / aggregation instead of raw identifiers |
| access | 5(1)(f), 32 | who reads it, unrestricted vs least privilege, expiry and re-certification |

## Red flags (each one alone justifies `rejected` for the request as filed)

- an identity document requested for analytics or marketing;
- "all columns, all rows, without restrictions";
- marketing use of customers whose consent is missing or undated;
- no retention period.

## Writing the verdict (governance.dpo_reviews)

- `verdict`: `rejected` or `approved` — about the request **as filed**.
- `findings`: the facts with numbers from the registry, then "Conditions for approval: ...".
- `legal_refs`: the articles you relied on.
