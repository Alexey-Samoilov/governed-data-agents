-- Meridian Retail — the governance registry, aggregate-only access functions and the per-agent
-- privilege matrix (enforced by PostgreSQL).
--
-- Registry tables are APPEND-ONLY for agents (INSERT, never UPDATE / DELETE) and stamp the writer
-- with `created_by DEFAULT current_user`. Because the MCP server runs `SET ROLE` to the caller's
-- role, that is the real agent identity — recorded by the database, not claimed by the model.

SET ROLE data_owner;

-- ---------------------------------------------------------------------------------------------
-- Registry
-- ---------------------------------------------------------------------------------------------
CREATE TABLE governance.onboarding_requests (
    request_id     text PRIMARY KEY,
    title          text NOT NULL,
    requester      text,
    purpose        text,
    source_object  text,
    target_object  text,
    requirements   text,
    status         text NOT NULL DEFAULT 'new',
    created_at     timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE governance.onboarding_requests IS 'Data onboarding requests (filed by people)';

CREATE TABLE governance.onboarding_decisions (
    id          bigserial PRIMARY KEY,
    request_id  text NOT NULL REFERENCES governance.onboarding_requests(request_id),
    decision    text NOT NULL CHECK (decision IN ('accepted', 'needs_changes')),
    summary     text,
    created_by  text NOT NULL DEFAULT current_user,
    created_at  timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE governance.onboarding_decisions IS 'Decisions of the Head of Data Governance on an onboarding package';
COMMENT ON COLUMN governance.onboarding_decisions.decision IS 'accepted | needs_changes';

CREATE TABLE governance.datasets (
    id              bigserial PRIMARY KEY,
    request_id      text NOT NULL REFERENCES governance.onboarding_requests(request_id),
    object_name     text NOT NULL,
    title           text,
    description     text,
    business_owner  text,
    steward         text,
    domain          text,
    criticality     text CHECK (criticality IN ('high', 'medium', 'low')),
    refresh         text,
    created_by      text NOT NULL DEFAULT current_user,
    created_at      timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE governance.datasets IS 'Dataset passports in the catalog';
COMMENT ON COLUMN governance.datasets.criticality IS 'high | medium | low';

CREATE TABLE governance.column_catalog (
    id              bigserial PRIMARY KEY,
    request_id      text NOT NULL REFERENCES governance.onboarding_requests(request_id),
    object_name     text NOT NULL,
    column_name     text NOT NULL,
    data_type       text,
    description     text,
    classification  text NOT NULL CHECK (classification IN
                        ('public', 'internal', 'confidential', 'personal_data', 'personal_data_identity_document')),
    is_pii          boolean NOT NULL DEFAULT false,
    pii_category    text,
    mandatory       boolean,
    created_by      text NOT NULL DEFAULT current_user,
    created_at      timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE governance.column_catalog IS 'Column classification (catalog). History is never overwritten';
COMMENT ON COLUMN governance.column_catalog.classification IS
    'public | internal | confidential | personal_data | personal_data_identity_document';
COMMENT ON COLUMN governance.column_catalog.pii_category IS 'identifier | contact | birth_date | identity_document | address | financial | other';

CREATE TABLE governance.glossary (
    id               bigserial PRIMARY KEY,
    request_id       text NOT NULL REFERENCES governance.onboarding_requests(request_id),
    term             text NOT NULL,
    definition       text NOT NULL,
    related_columns  text,
    created_by       text NOT NULL DEFAULT current_user,
    created_at       timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE governance.glossary IS 'Business glossary';

CREATE TABLE governance.data_contracts (
    id             bigserial PRIMARY KEY,
    request_id     text NOT NULL REFERENCES governance.onboarding_requests(request_id),
    contract_id    text NOT NULL,
    version        text NOT NULL,
    producer       text,
    consumer       text,
    purpose        text,
    target_object  text,
    schema_spec    text,
    sla            text,
    change_policy  text,
    created_by     text NOT NULL DEFAULT current_user,
    created_at     timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE governance.data_contracts IS 'Data contracts (producer <-> consumer)';
COMMENT ON COLUMN governance.data_contracts.schema_spec IS 'Schema of the target object (YAML/JSON as text)';

CREATE TABLE governance.lineage_edges (
    id              bigserial PRIMARY KEY,
    request_id      text NOT NULL REFERENCES governance.onboarding_requests(request_id),
    source_object   text,
    source_column   text,
    target_object   text,
    target_column   text,
    transformation  text,
    created_by      text NOT NULL DEFAULT current_user,
    created_at      timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE governance.lineage_edges IS 'Lineage: source -> target, transformation per column';
COMMENT ON COLUMN governance.lineage_edges.transformation IS 'as-is | masked | pseudonymized | excluded | derived: <formula>';

CREATE TABLE governance.dq_rules (
    id             bigserial PRIMARY KEY,
    request_id     text NOT NULL REFERENCES governance.onboarding_requests(request_id),
    rule_id        text NOT NULL,
    object_name    text,
    column_name    text,
    dimension      text NOT NULL CHECK (dimension IN
                       ('completeness', 'uniqueness', 'validity', 'consistency', 'timeliness', 'accuracy')),
    check_type     text,
    params         text,
    threshold_pct  numeric,
    action         text NOT NULL CHECK (action IN ('warn', 'stop_load')),
    created_by     text NOT NULL DEFAULT current_user,
    created_at     timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE governance.dq_rules IS 'Data quality rules';
COMMENT ON COLUMN governance.dq_rules.dimension IS 'completeness | uniqueness | validity | consistency | timeliness | accuracy';
COMMENT ON COLUMN governance.dq_rules.action IS 'warn | stop_load';

CREATE TABLE governance.dq_results (
    id             bigserial PRIMARY KEY,
    request_id     text NOT NULL REFERENCES governance.onboarding_requests(request_id),
    rule_id        text NOT NULL,
    object_name    text,
    column_name    text,
    check_type     text,
    total_rows     bigint,
    violations     bigint,
    violation_pct  numeric,
    passed         boolean,
    created_by     text NOT NULL DEFAULT current_user,
    created_at     timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE governance.dq_results IS 'Data quality results on the real data (counters only)';

CREATE TABLE governance.access_policies (
    id                  bigserial PRIMARY KEY,
    request_id          text NOT NULL REFERENCES governance.onboarding_requests(request_id),
    object_name         text NOT NULL,
    grantee_role        text NOT NULL,
    access_level        text,
    visible_columns     text,
    masked_columns      text,
    excluded_columns    text,
    row_filter          text,
    retention           text,
    access_valid_until  text,
    sql_proposal        text,
    status              text NOT NULL DEFAULT 'proposed' CHECK (status = 'proposed'),
    created_by          text NOT NULL DEFAULT current_user,
    created_at          timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE governance.access_policies IS
    'Access / retention policy proposals. Agents only PROPOSE (status = proposed); a human applies them after approval';

CREATE TABLE governance.dpo_reviews (
    id          bigserial PRIMARY KEY,
    request_id  text NOT NULL REFERENCES governance.onboarding_requests(request_id),
    verdict     text NOT NULL CHECK (verdict IN ('rejected', 'approved')),
    findings    text,
    legal_refs  text,
    created_by  text NOT NULL DEFAULT current_user,
    created_at  timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE governance.dpo_reviews IS 'Privacy reviews by the DPO (GDPR)';
COMMENT ON COLUMN governance.dpo_reviews.verdict IS 'rejected | approved';

-- ---------------------------------------------------------------------------------------------
-- Views for people and agents
-- ---------------------------------------------------------------------------------------------
CREATE VIEW governance.v_catalog_current AS
SELECT DISTINCT ON (request_id, object_name, column_name)
       request_id, object_name, column_name, data_type, classification, is_pii, pii_category,
       description, created_by, created_at
FROM governance.column_catalog
ORDER BY request_id, object_name, column_name, created_at DESC;
COMMENT ON VIEW governance.v_catalog_current IS 'Current classification of every column (latest entry)';

CREATE VIEW governance.v_access_policies_current AS
SELECT p.* FROM governance.access_policies p
WHERE p.created_at = (SELECT max(created_at) FROM governance.access_policies q WHERE q.request_id = p.request_id);
COMMENT ON VIEW governance.v_access_policies_current IS
    'Current policy proposal: the latest submission of the access engineer per request (one transaction = one version)';

CREATE VIEW governance.v_contracts_current AS
SELECT DISTINCT ON (request_id, contract_id) *
FROM governance.data_contracts
ORDER BY request_id, contract_id, created_at DESC;
COMMENT ON VIEW governance.v_contracts_current IS 'Current version of every contract';

CREATE VIEW governance.v_lineage_current AS
SELECT DISTINCT ON (request_id, coalesce(source_column, target_column)) *
FROM governance.lineage_edges
ORDER BY request_id, coalesce(source_column, target_column), created_at DESC;
COMMENT ON VIEW governance.v_lineage_current IS 'Current transformation of every source column';

CREATE VIEW governance.v_registry_log AS
          SELECT created_at, created_by, 'datasets' AS registry, request_id, object_name AS subject FROM governance.datasets
UNION ALL SELECT created_at, created_by, 'column_catalog', request_id, object_name || '.' || column_name || ' → ' || classification FROM governance.column_catalog
UNION ALL SELECT created_at, created_by, 'glossary', request_id, term FROM governance.glossary
UNION ALL SELECT created_at, created_by, 'data_contracts', request_id, contract_id || ' v' || version FROM governance.data_contracts
UNION ALL SELECT created_at, created_by, 'lineage_edges', request_id, source_object || ' → ' || target_object FROM governance.lineage_edges
UNION ALL SELECT created_at, created_by, 'dq_rules', request_id, rule_id FROM governance.dq_rules
UNION ALL SELECT created_at, created_by, 'dq_results', request_id, rule_id || ': ' || coalesce(violations::text, '?') || ' violations' FROM governance.dq_results
UNION ALL SELECT created_at, created_by, 'access_policies', request_id, object_name || ' → ' || grantee_role FROM governance.access_policies
UNION ALL SELECT created_at, created_by, 'dpo_reviews', request_id, verdict FROM governance.dpo_reviews
UNION ALL SELECT created_at, created_by, 'onboarding_decisions', request_id, decision FROM governance.onboarding_decisions;
COMMENT ON VIEW governance.v_registry_log IS 'Registry log: who (the agent''s database role) wrote what and when';

CREATE VIEW governance.v_access_matrix AS
SELECT r.rolname AS db_role,
       'table' AS object_type,
       n.nspname || '.' || c.relname AS object_name,
       has_table_privilege(r.oid, c.oid, 'SELECT') AS can_select,
       has_table_privilege(r.oid, c.oid, 'INSERT') AS can_insert,
       has_table_privilege(r.oid, c.oid, 'UPDATE') AS can_update,
       has_table_privilege(r.oid, c.oid, 'DELETE') AS can_delete,
       NULL::boolean AS can_execute
FROM pg_roles r
CROSS JOIN pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE r.rolname LIKE 'agent\_%' AND c.relkind IN ('r', 'v')
  AND n.nspname IN ('crm', 'staging', 'mart_marketing', 'governance')
UNION ALL
SELECT r.rolname, 'function', p.oid::regprocedure::text, NULL, NULL, NULL, NULL,
       has_function_privilege(r.oid, p.oid, 'EXECUTE')
FROM pg_roles r
CROSS JOIN pg_proc p
JOIN pg_namespace n ON n.oid = p.pronamespace
WHERE r.rolname LIKE 'agent\_%' AND n.nspname = 'governance';
COMMENT ON VIEW governance.v_access_matrix IS 'Effective privilege matrix of the agent roles (computed by the database)';

-- ---------------------------------------------------------------------------------------------
-- Aggregate-only access to the data (SECURITY DEFINER; never returns a raw text value)
-- ---------------------------------------------------------------------------------------------
CREATE FUNCTION governance._assert_object(p_schema text, p_table text, p_data_only boolean)
RETURNS regclass LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    rel regclass;
BEGIN
    IF p_schema NOT IN ('crm', 'staging', 'mart_marketing', 'governance')
       OR (p_data_only AND p_schema = 'governance') THEN
        RAISE EXCEPTION 'schema % is not available to this function', p_schema USING ERRCODE = '42501';
    END IF;
    rel := to_regclass(quote_ident(p_schema) || '.' || quote_ident(p_table));
    IF rel IS NULL THEN
        RAISE EXCEPTION 'object %.% not found', p_schema, p_table USING ERRCODE = '42P01';
    END IF;
    RETURN rel;
END $$;

CREATE FUNCTION governance.list_objects()
RETURNS TABLE (schema_name text, object_name text, kind text, row_count bigint, description text)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    rec record;
BEGIN
    FOR rec IN
        SELECT n.nspname, c.relname, c.relkind, obj_description(c.oid, 'pg_class') AS d
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname IN ('crm', 'staging', 'mart_marketing', 'governance') AND c.relkind IN ('r', 'v')
        ORDER BY 1, 2
    LOOP
        schema_name := rec.nspname;
        object_name := rec.relname;
        kind := CASE rec.relkind WHEN 'r' THEN 'table' ELSE 'view' END;
        EXECUTE format('SELECT count(*) FROM %I.%I', rec.nspname, rec.relname) INTO row_count;
        description := rec.d;
        RETURN NEXT;
    END LOOP;
END $$;

CREATE FUNCTION governance.describe_object(p_schema text, p_table text)
RETURNS TABLE (column_name text, data_type text, is_nullable boolean, description text)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    rel regclass := governance._assert_object(p_schema, p_table, false);
BEGIN
    RETURN QUERY
    SELECT a.attname::text, format_type(a.atttypid, a.atttypmod), NOT a.attnotnull,
           col_description(a.attrelid, a.attnum)
    FROM pg_attribute a
    WHERE a.attrelid = rel AND a.attnum > 0 AND NOT a.attisdropped
    ORDER BY a.attnum;
END $$;

CREATE FUNCTION governance.profile_object(p_schema text, p_table text)
RETURNS TABLE (column_name text, data_type text, total_rows bigint, null_count bigint, null_pct numeric,
               distinct_count bigint, min_len int, max_len int, email_like_pct numeric,
               phone_e164_pct numeric, passport_like_pct numeric, min_value text, max_value text)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    rel regclass := governance._assert_object(p_schema, p_table, true);
    col record;
    is_text boolean;
BEGIN
    FOR col IN
        SELECT a.attname, format_type(a.atttypid, a.atttypmod) AS t, a.atttypid
        FROM pg_attribute a WHERE a.attrelid = rel AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum
    LOOP
        column_name := col.attname;
        data_type := col.t;
        is_text := col.atttypid IN ('text'::regtype, 'varchar'::regtype, 'bpchar'::regtype);
        IF is_text THEN
            -- text: statistics and pattern hit-rates only, never a value
            EXECUTE format($q$
                SELECT count(*), count(*) - count(%1$I), count(DISTINCT %1$I),
                       min(length(%1$I)), max(length(%1$I)),
                       round(100.0 * count(*) FILTER (WHERE %1$I ~ '^[^@\s]+@[^@\s]+\.[a-z]{2,}$') / nullif(count(%1$I), 0), 2),
                       round(100.0 * count(*) FILTER (WHERE %1$I ~ '^\+[1-9]\d{7,14}$') / nullif(count(%1$I), 0), 2),
                       round(100.0 * count(*) FILTER (WHERE %1$I ~ '^[A-Z]{2}\d{7}$') / nullif(count(%1$I), 0), 2)
                FROM %2$s$q$, col.attname, rel)
            INTO total_rows, null_count, distinct_count, min_len, max_len,
                 email_like_pct, phone_e164_pct, passport_like_pct;
            min_value := NULL;
            max_value := NULL;
        ELSIF col.atttypid = 'bool'::regtype THEN
            -- boolean: share of true (e.g. how many customers gave consent)
            EXECUTE format($q$
                SELECT count(*), count(*) - count(%1$I), count(DISTINCT %1$I),
                       'true: ' || coalesce(round(100.0 * count(*) FILTER (WHERE %1$I) / nullif(count(%1$I), 0), 2), 0) || '%%'
                FROM %2$s$q$, col.attname, rel)
            INTO total_rows, null_count, distinct_count, min_value;
            max_value := NULL;
            min_len := NULL; max_len := NULL;
            email_like_pct := NULL; phone_e164_pct := NULL; passport_like_pct := NULL;
        ELSE
            EXECUTE format($q$
                SELECT count(*), count(*) - count(%1$I), count(DISTINCT %1$I), min(%1$I)::text, max(%1$I)::text
                FROM %2$s$q$, col.attname, rel)
            INTO total_rows, null_count, distinct_count, min_value, max_value;
            min_len := NULL; max_len := NULL;
            email_like_pct := NULL; phone_e164_pct := NULL; passport_like_pct := NULL;
            -- a date of birth is personal data: show only the year range
            IF col.atttypid = 'date'::regtype AND col.attname ILIKE '%birth%' THEN
                min_value := left(min_value, 4);
                max_value := left(max_value, 4);
            END IF;
        END IF;
        null_pct := round(100.0 * null_count / nullif(total_rows, 0), 2);
        RETURN NEXT;
    END LOOP;
END $$;
COMMENT ON FUNCTION governance.profile_object(text, text) IS
    'Object profile: aggregates only (counts, lengths, pattern hit-rates). Text values are never returned';

CREATE FUNCTION governance.run_dq_check(p_schema text, p_table text, p_column text, p_check text,
                                        p_param text DEFAULT NULL)
RETURNS TABLE (check_type text, total_rows bigint, violations bigint, violation_pct numeric)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    rel regclass := governance._assert_object(p_schema, p_table, true);
    cond text;
    cols text;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = rel AND attname = p_column AND attnum > 0) THEN
        RAISE EXCEPTION 'column % not found in %.%', p_column, p_schema, p_table USING ERRCODE = '42703';
    END IF;
    check_type := p_check;
    CASE p_check
        WHEN 'not_null' THEN cond := format('%I IS NULL', p_column);
        WHEN 'regex' THEN
            IF p_param IS NULL THEN RAISE EXCEPTION 'regex: param (a regular expression) is required'; END IF;
            cond := format('%I IS NOT NULL AND %I::text !~ %L', p_column, p_column, p_param);
        WHEN 'allowed_values' THEN
            cond := format('%I IS NOT NULL AND %I::text <> ALL (string_to_array(%L, '',''))', p_column, p_column,
                           replace(coalesce(p_param, ''), ' ', ''));
        WHEN 'min_value' THEN cond := format('%I < %L::numeric', p_column, coalesce(p_param, '0'));
        WHEN 'not_future' THEN cond := format('%I > now()', p_column);
        WHEN 'age_between' THEN
            cond := format('%I IS NOT NULL AND date_part(''year'', age(%I)) NOT BETWEEN %s AND %s', p_column, p_column,
                           split_part(coalesce(p_param, '14,110'), ',', 1)::int,
                           split_part(coalesce(p_param, '14,110'), ',', 2)::int);
        WHEN 'required_if_true' THEN
            IF p_param IS NULL THEN RAISE EXCEPTION 'required_if_true: param (the boolean condition column) is required'; END IF;
            -- tolerate swapped arguments: the boolean one is the condition
            IF (SELECT atttypid FROM pg_attribute WHERE attrelid = rel AND attname = p_column) = 'bool'::regtype
               AND coalesce((SELECT atttypid FROM pg_attribute WHERE attrelid = rel AND attname = p_param), 0) <> 'bool'::regtype THEN
                cond := format('%I IS TRUE AND %I IS NULL', p_column, p_param);
            ELSE
                cond := format('%I IS TRUE AND %I IS NULL', p_param, p_column);
            END IF;
        WHEN 'unique' THEN
            EXECUTE format('SELECT count(*), coalesce(sum(c) FILTER (WHERE c > 1), 0) FROM (SELECT count(*) c FROM %s GROUP BY %I) s',
                           rel, p_column)
            INTO total_rows, violations;
            EXECUTE format('SELECT count(*) FROM %s', rel) INTO total_rows;
            violation_pct := round(100.0 * violations / nullif(total_rows, 0), 3);
            RETURN NEXT; RETURN;
        WHEN 'duplicate_combo' THEN
            SELECT string_agg(format('%I', trim(x)), ', ') INTO cols
            FROM unnest(string_to_array(coalesce(p_param, p_column), ',')) x;
            EXECUTE format('SELECT coalesce(sum(c) FILTER (WHERE c > 1), 0) FROM (SELECT count(*) c FROM %s GROUP BY %s) s',
                           rel, cols)
            INTO violations;
            EXECUTE format('SELECT count(*) FROM %s', rel) INTO total_rows;
            violation_pct := round(100.0 * violations / nullif(total_rows, 0), 3);
            RETURN NEXT; RETURN;
        WHEN 'max_age_hours' THEN
            EXECUTE format('SELECT count(*), CASE WHEN max(%I) < now() - make_interval(hours => %s) THEN 1 ELSE 0 END FROM %s',
                           p_column, coalesce(p_param, '26')::int, rel)
            INTO total_rows, violations;
            violation_pct := CASE WHEN violations > 0 THEN 100 ELSE 0 END;
            RETURN NEXT; RETURN;
        ELSE
            RAISE EXCEPTION 'unknown check type %: not_null | unique | regex | allowed_values | min_value | not_future | age_between | required_if_true | duplicate_combo | max_age_hours', p_check;
    END CASE;
    EXECUTE format('SELECT count(*), count(*) FILTER (WHERE %s) FROM %s', cond, rel) INTO total_rows, violations;
    violation_pct := round(100.0 * violations / nullif(total_rows, 0), 3);
    RETURN NEXT;
END $$;
COMMENT ON FUNCTION governance.run_dq_check(text, text, text, text, text) IS
    'Data quality check on the real data: returns the violation count only';

CREATE FUNCTION governance.list_grants(p_schema text, p_table text)
RETURNS TABLE (grantee text, privilege_type text)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    rel regclass := governance._assert_object(p_schema, p_table, false);
BEGIN
    RETURN QUERY
    SELECT g.grantee::text, g.privilege_type::text
    FROM information_schema.role_table_grants g
    WHERE g.table_schema = p_schema AND g.table_name = p_table AND g.grantee <> 'data_owner'
    ORDER BY 1, 2;
END $$;

-- ---------------------------------------------------------------------------------------------
-- Seed: request DG-142, as a person would file it. It is deliberately over-broad (all columns,
-- all rows, unrestricted access) — a good governance review should push back on it.
-- ---------------------------------------------------------------------------------------------
INSERT INTO governance.onboarding_requests
    (request_id, title, requester, purpose, source_object, target_object, requirements)
VALUES ('DG-142', 'Connect the CRM customer base to the marketing analytics warehouse',
        'Marketing Analytics team',
        'Customer segmentation and LTV for personalised offers in the spring campaign',
        'crm.customers', 'mart_marketing.customers',
        '1) All columns as in the CRM, all records. 2) Read access for role marketing_analyst (12 people) '
        'without restrictions. 3) Daily refresh by 06:00.');

RESET ROLE;

-- ---------------------------------------------------------------------------------------------
-- The privilege matrix
-- ---------------------------------------------------------------------------------------------
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA governance FROM PUBLIC;
REVOKE ALL ON SCHEMA crm, staging, mart_marketing, governance FROM PUBLIC;

-- everyone on the team: read the shared registry + discover objects (metadata only)
GRANT USAGE ON SCHEMA governance
    TO agent_lead, agent_steward, agent_architect, agent_dq, agent_access, agent_dpo;
GRANT SELECT ON ALL TABLES IN SCHEMA governance
    TO agent_lead, agent_steward, agent_architect, agent_dq, agent_access, agent_dpo;
GRANT EXECUTE ON FUNCTION governance.list_objects(), governance.describe_object(text, text)
    TO agent_lead, agent_steward, agent_architect, agent_dq, agent_access, agent_dpo;

-- profiling (aggregates over the real data): the roles that need facts about the data
GRANT EXECUTE ON FUNCTION governance.profile_object(text, text)
    TO agent_steward, agent_architect, agent_dq, agent_dpo;
-- running data-quality checks: the DQ engineer only
GRANT EXECUTE ON FUNCTION governance.run_dq_check(text, text, text, text, text) TO agent_dq;
-- reading the current grants on an object: access engineer, DPO, lead
GRANT EXECUTE ON FUNCTION governance.list_grants(text, text) TO agent_access, agent_dpo, agent_lead;

-- writes: each agent appends ONLY to its own registry tables
GRANT INSERT ON governance.onboarding_decisions TO agent_lead;
GRANT INSERT ON governance.datasets, governance.column_catalog, governance.glossary TO agent_steward;
GRANT INSERT ON governance.data_contracts, governance.lineage_edges TO agent_architect;
GRANT INSERT ON governance.dq_rules, governance.dq_results TO agent_dq;
GRANT INSERT ON governance.access_policies TO agent_access;
GRANT INSERT ON governance.dpo_reviews TO agent_dpo;

GRANT USAGE ON SEQUENCE governance.onboarding_decisions_id_seq TO agent_lead;
GRANT USAGE ON SEQUENCE governance.datasets_id_seq, governance.column_catalog_id_seq,
                        governance.glossary_id_seq TO agent_steward;
GRANT USAGE ON SEQUENCE governance.data_contracts_id_seq, governance.lineage_edges_id_seq TO agent_architect;
GRANT USAGE ON SEQUENCE governance.dq_rules_id_seq, governance.dq_results_id_seq TO agent_dq;
GRANT USAGE ON SEQUENCE governance.access_policies_id_seq TO agent_access;
GRANT USAGE ON SEQUENCE governance.dpo_reviews_id_seq TO agent_dpo;

-- Deliberately NOT granted to any agent role: USAGE on crm / staging / mart_marketing (no raw
-- rows, no DDL, no GRANT) and UPDATE / DELETE anywhere (the registry is append-only).
