-- The HUMAN step after approval: build the marketing mart the way the data owner and the DPO decided
-- in the review of DG-142. Agents cannot run this — they have no USAGE on the data schemas, and the
-- registry only holds `proposed` policies. A person applies it, as in a real governance process.
--
--   make apply-mart      (or: docker compose exec -T db psql -U meridian_admin -d meridian < db/apply_approved_mart.sql)
--
-- The decision implemented here (an example of what the team typically recommends):
--   * passport_number is NOT loaded (data minimisation);
--   * only customers with marketing_consent = true AND a recorded consent_date;
--   * full_name / phone / email masked, birth_date -> age group, customer_id -> salted pseudonym;
--   * retention: 3 years from the last purchase — older customers are not in the mart;
--   * marketing_analyst gets SELECT on the mart only; raw CRM access stays with crm_operator.

BEGIN;

DROP TABLE IF EXISTS mart_marketing.customers;

CREATE TABLE mart_marketing.customers AS
SELECT encode(sha256(convert_to('meridian-demo-salt:' || c.customer_id, 'UTF8')), 'hex') AS customer_key,
       split_part(c.full_name, ' ', 1) || ' ' || left(split_part(c.full_name, ' ', 2), 1) || '.' AS name_masked,
       '+** *** ***' || right(regexp_replace(c.phone, '\D', '', 'g'), 2)                       AS phone_masked,
       left(c.email, 1) || '***@' || split_part(c.email, '@', 2)                                AS email_masked,
       c.city,
       CASE WHEN date_part('year', age(c.birth_date)) < 25 THEN '18-24'
            WHEN date_part('year', age(c.birth_date)) < 35 THEN '25-34'
            WHEN date_part('year', age(c.birth_date)) < 45 THEN '35-44'
            WHEN date_part('year', age(c.birth_date)) < 55 THEN '45-54'
            ELSE '55+' END                                                                      AS age_group,
       c.segment,
       c.ltv_eur,
       c.consent_date,
       c.last_purchase_at,
       now()                                                                                    AS loaded_at
FROM crm.customers c
WHERE c.marketing_consent
  AND c.consent_date IS NOT NULL
  AND c.consent_date <= current_date
  AND c.last_purchase_at >= now() - interval '3 years';

ALTER TABLE mart_marketing.customers OWNER TO data_owner;
COMMENT ON TABLE mart_marketing.customers IS
    'DG-142 marketing mart: consented customers only, personal data masked, no passports; kept 3 years after the last purchase';

GRANT USAGE ON SCHEMA mart_marketing TO marketing_analyst;
GRANT SELECT ON mart_marketing.customers TO marketing_analyst;

UPDATE governance.onboarding_requests SET status = 'applied' WHERE request_id = 'DG-142';

COMMIT;

-- What a marketing analyst actually sees (run as that role):
SET ROLE marketing_analyst;
SELECT name_masked, phone_masked, email_masked, city, age_group, segment, ltv_eur
FROM mart_marketing.customers ORDER BY ltv_eur DESC LIMIT 5;
SELECT count(*) AS rows_in_mart FROM mart_marketing.customers;
RESET ROLE;
