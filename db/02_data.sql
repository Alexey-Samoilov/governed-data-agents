-- Meridian Retail — deterministic SYNTHETIC data (there is no real person behind any row).
--
-- 50 000 customers + 150 000 orders, generated with a fixed seed so every rebuild is identical.
-- E-mails use the RFC 2606 reserved example.* domains; phones / passports / cards are random digits.
--
-- Planted data-quality defects (what the DQ agent is expected to find — the exact counts are facts
-- of THIS database and are reported by the tools, never guessed):
--   * ~1.5% malformed e-mails (no "@", a space, a double "@")
--   * ~2% phones not in E.164 ("00" prefix with spaces, local format with brackets and dashes)
--   * 60 duplicate customers (same full_name + e-mail + phone as another record)
--   * 300 rows with marketing_consent = true but consent_date IS NULL
--   * 12 negative ltv_eur, 5 created_at in the future, 20 implausible birth dates
--   * 30 non-dictionary segment values ('VIP ', 'unknown', 'Regular')

SELECT setseed(0.42);

CREATE TEMP TABLE _names AS SELECT
  ARRAY['James','Emma','Lucas','Mia','Noah','Sofia','Liam','Anna','Elias','Lena',
        'Leon','Clara','Paul','Julia','Felix','Laura','Jonas','Marie','David','Sara',
        'Daniel','Nina','Adam','Eva','Max','Lea','Oscar','Ida','Hugo','Alice',
        'Theo','Ella','Victor','Zoe','Martin','Iris','Simon','Maya','Peter','Rosa'] AS first,
  ARRAY['Smith','Muller','Garcia','Rossi','Martin','Novak','Jansen','Dubois','Silva','Kowalski',
        'Schmidt','Bernard','Lopez','Bianchi','Fischer','Peeters','Weber','Moreau','Costa','Nowak',
        'Wagner','Laurent','Romero','Ricci','Becker','Visser','Hofmann','Leroy','Ferreira','Wojcik'] AS last,
  ARRAY['Berlin','Berlin','Munich','Hamburg','Amsterdam','Rotterdam','Paris','Lyon',
        'Madrid','Barcelona','Milan','Vienna','Prague','Warsaw','Lisbon'] AS cities,
  ARRAY['49','49','49','49','31','31','33','33','34','34','39','43','420','48','351'] AS cc,
  ARRAY['Main Street','Station Road','Park Avenue','Mill Lane','Church Street','High Street',
        'King Street','Garden Road','River Walk','Lake View','Market Square','Oak Lane'] AS streets;

CREATE TEMP TABLE _gen AS
SELECT g AS id,
       1 + floor(random() * 40)::int AS i_first,
       1 + floor(random() * 30)::int AS i_last,
       1 + floor(random() * 15)::int AS i_city,
       1 + floor(random() * 12)::int AS i_street,
       random() AS r_mail, random() AS r_phone, random() AS r_pass, random() AS r_card,
       random() AS r_seg, random() AS r_consent, random() AS r_purchase,
       now() - (random() * interval '6 years') AS created_at,
       (current_date - (18 * 365 + floor(random() * 62 * 365))::int) AS birth_date,
       round((exp(random() * 4.5 + 4))::numeric, 2) AS ltv
FROM generate_series(1, 50000) g;

INSERT INTO crm.customers
SELECT g.id,
       n.first[g.i_first] || ' ' || n.last[g.i_last],
       CASE WHEN g.r_phone < 0.01
                 THEN '00' || n.cc[g.i_city] || ' ' || (150000000 + floor(random() * 49999999))::bigint::text
            WHEN g.r_phone < 0.02
                 THEN '(0' || lpad(floor(random() * 1000)::text, 3, '0') || ') '
                      || lpad(floor(random() * 1000)::text, 3, '0') || '-' || lpad(floor(random() * 10000)::text, 4, '0')
            ELSE '+' || n.cc[g.i_city] || (150000000 + floor(random() * 49999999))::bigint::text END,
       CASE WHEN g.r_mail < 0.005 THEN lower(n.last[g.i_last]) || g.id || 'example.com'
            WHEN g.r_mail < 0.010 THEN lower(n.last[g.i_last]) || ' ' || g.id || '@example.org'
            WHEN g.r_mail < 0.015 THEN lower(n.last[g.i_last]) || g.id || '@@example.net'
            ELSE lower(n.first[g.i_first]) || '.' || lower(n.last[g.i_last]) || g.id
                 || '@example.' || (ARRAY['com','org','net'])[1 + (g.id % 3)] END,
       g.birth_date,
       CASE WHEN g.r_pass < 0.35
            THEN chr(65 + floor(random() * 26)::int) || chr(65 + floor(random() * 26)::int)
                 || lpad(floor(random() * 10000000)::text, 7, '0') END,
       (1 + floor(random() * 120))::int || ' ' || n.streets[g.i_street] || ', ' || n.cities[g.i_city],
       n.cities[g.i_city],
       CASE WHEN g.r_card < 0.8 THEN '2' || lpad(floor(random() * 1e15)::bigint::text, 15, '0') END,
       CASE WHEN g.r_seg < 0.25 THEN 'new' WHEN g.r_seg < 0.70 THEN 'regular'
            WHEN g.r_seg < 0.80 THEN 'vip' ELSE 'churn_risk' END,
       g.ltv,
       (g.r_consent < 0.62),
       CASE WHEN g.r_consent < 0.62 THEN (g.created_at + random() * interval '30 days')::date END,
       g.created_at,
       g.created_at,
       CASE WHEN g.r_purchase < 0.92 THEN g.created_at + random() * (now() - g.created_at) END
FROM _gen g CROSS JOIN _names n;

UPDATE crm.customers SET updated_at = greatest(created_at, coalesce(last_purchase_at, created_at))
                                     + (random() * interval '20 days');
UPDATE crm.customers SET updated_at = now() - (random() * interval '20 hours') WHERE customer_id % 50 = 0;
UPDATE crm.customers SET updated_at = now() WHERE updated_at > now();

-- ---- planted defects ------------------------------------------------------------------------
-- 60 duplicates: the same person registered twice (name + e-mail + phone copied)
UPDATE crm.customers d SET full_name = s.full_name, email = s.email, phone = s.phone,
                           birth_date = s.birth_date, city = s.city
FROM crm.customers s WHERE d.customer_id BETWEEN 49941 AND 50000 AND s.customer_id = d.customer_id - 40000;
-- 300 consents without a consent date
UPDATE crm.customers SET consent_date = NULL
WHERE customer_id IN (SELECT customer_id FROM crm.customers WHERE marketing_consent
                      ORDER BY customer_id LIMIT 300 OFFSET 1000);
-- 12 negative LTV
UPDATE crm.customers SET ltv_eur = -ltv_eur
WHERE customer_id IN (SELECT customer_id FROM crm.customers ORDER BY customer_id LIMIT 12 OFFSET 7000);
-- 5 registrations in the future
UPDATE crm.customers SET created_at = now() + interval '40 days'
WHERE customer_id IN (SELECT customer_id FROM crm.customers ORDER BY customer_id LIMIT 5 OFFSET 12000);
-- 20 implausible birth dates (age > 110 or < 14)
UPDATE crm.customers
SET birth_date = CASE WHEN customer_id % 2 = 0 THEN DATE '1900-01-01' ELSE current_date - 365 * 5 END
WHERE customer_id IN (SELECT customer_id FROM crm.customers ORDER BY customer_id LIMIT 20 OFFSET 15000);
-- 30 non-dictionary segments
UPDATE crm.customers SET segment = (ARRAY['VIP ','unknown','Regular'])[1 + (customer_id % 3)]
WHERE customer_id IN (SELECT customer_id FROM crm.customers ORDER BY customer_id LIMIT 30 OFFSET 21000);

-- ---- orders ---------------------------------------------------------------------------------
INSERT INTO crm.orders
SELECT o, c.customer_id,
       c.created_at + random() * (now() - c.created_at),
       round((5 + random() * 495)::numeric, 2),
       (ARRAY['store','store','online','app'])[1 + floor(random() * 4)::int],
       c.city
FROM generate_series(1, 150000) o
JOIN crm.customers c ON c.customer_id = 1 + ((o * 7919) % 50000);

ANALYZE crm.customers;
ANALYZE crm.orders;
