---
name: pii-classification
description: How to classify columns (public / internal / confidential / personal_data / identity documents) from metadata and aggregate profiles, without seeing values.
applies_to: [steward, architect, dpo]
---
# Classifying columns without seeing the data

You never see row values. Classify from three kinds of evidence, in this order:

1. **Name and comment** of the column (`describe_object`).
2. **Pattern hit-rates** from `profile_object`: `email_like_pct`, `phone_e164_pct`,
   `passport_like_pct`. A column called `notes` where 30% of values look like e-mails holds
   personal data, whatever its name says.
3. **Cardinality**: `distinct_count` close to `total_rows` means the column can single out a
   person (an identifier), even if it is "just an id".

## Classes (governance.column_catalog.classification)

| class | use for | examples |
|---|---|---|
| `personal_data_identity_document` | official identity documents | passport, national id, driving licence numbers |
| `personal_data` | anything that identifies or contacts a person, directly or by joining | name, e-mail, phone, address, date of birth, customer id, card numbers |
| `confidential` | business-sensitive, not personal on its own | revenue, LTV, margins |
| `internal` | operational attributes | segment, flags, timestamps, city |
| `public` | already published | product catalogue |

Set `is_pii = true` for both personal classes. `pii_category` is one of:
`identifier | contact | birth_date | identity_document | address | financial | other`.

## Rules of thumb

- When in doubt between two classes, pick the stricter one and say why in `description`.
- Quasi-identifiers (city, age, gender) are `internal` alone but become identifying together —
  mention it in the description so the architect can generalise them (e.g. age groups).
- `mandatory` = the column is NOT NULL in the source (`is_nullable = False`).
- Classify every column exactly once per request; the catalog keeps history, the latest row wins.
