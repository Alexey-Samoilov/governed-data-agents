-- Meridian Retail — schemas, business roles and one database role per agent.
--
-- A fictional retail chain: a CRM source, staging / marketing-mart layers and the `governance`
-- registry the agent team writes into. ALL personal data here is SYNTHETIC (02_data.sql) —
-- there is no real person behind any row.
--
-- Access model (enforced by PostgreSQL itself, not by prompts):
--   * one NOLOGIN role per agent (agent_*), least privilege granted in 03_governance.sql;
--   * the MCP server logs in as `mcp_gateway` (NOINHERIT, no rights of its own) and runs
--     `SET ROLE <calling agent's role>` for every tool call, so each statement executes with
--     exactly that agent's rights;
--   * no agent role can read raw CRM rows: profiling and data-quality checks go through
--     SECURITY DEFINER functions that return aggregates only (counts, lengths, pattern hits).

CREATE SCHEMA crm;
CREATE SCHEMA staging;
CREATE SCHEMA mart_marketing;
CREATE SCHEMA governance;

COMMENT ON SCHEMA crm IS 'Source: Meridian CRM (synthetic demo data)';
COMMENT ON SCHEMA staging IS 'Raw landing layer for source loads';
COMMENT ON SCHEMA mart_marketing IS 'Marketing analytics mart (built only after a human approves the request)';
COMMENT ON SCHEMA governance IS 'Data governance registry: catalog, contracts, lineage, DQ, access policies, privacy reviews';

-- Owner of the data and of the SECURITY DEFINER aggregate functions.
CREATE ROLE data_owner NOLOGIN;

-- Business roles from the DG-142 scenario (granted by a human AFTER approval, never by agents).
CREATE ROLE marketing_analyst NOLOGIN;
CREATE ROLE crm_operator NOLOGIN;

-- One database role per agent (the privilege matrix lives in 03_governance.sql).
CREATE ROLE agent_lead NOLOGIN;
CREATE ROLE agent_steward NOLOGIN;
CREATE ROLE agent_architect NOLOGIN;
CREATE ROLE agent_dq NOLOGIN;
CREATE ROLE agent_access NOLOGIN;
CREATE ROLE agent_dpo NOLOGIN;
-- Default-deny identity for an unknown or missing caller: USAGE on nothing.
CREATE ROLE agent_unknown NOLOGIN;

COMMENT ON ROLE agent_lead IS 'Agent "lead" (Head of Data Governance)';
COMMENT ON ROLE agent_steward IS 'Agent "steward" (Data Steward)';
COMMENT ON ROLE agent_architect IS 'Agent "architect" (Data Architect)';
COMMENT ON ROLE agent_dq IS 'Agent "dq" (Data Quality Engineer)';
COMMENT ON ROLE agent_access IS 'Agent "access" (Access & Retention Engineer)';
COMMENT ON ROLE agent_dpo IS 'Agent "dpo" (Data Protection Officer)';

-- The MCP server's login: NOINHERIT, so it holds NO rights of its own — only the ability to
-- SET ROLE to an agent role. Its password is set by 04_mcp_login.sh from the environment.
CREATE ROLE mcp_gateway NOLOGIN NOINHERIT;
GRANT agent_lead, agent_steward, agent_architect, agent_dq, agent_access, agent_dpo, agent_unknown
    TO mcp_gateway;

REVOKE ALL ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON DATABASE meridian FROM PUBLIC;
GRANT CONNECT ON DATABASE meridian TO mcp_gateway;

ALTER SCHEMA crm OWNER TO data_owner;
ALTER SCHEMA staging OWNER TO data_owner;
ALTER SCHEMA mart_marketing OWNER TO data_owner;
ALTER SCHEMA governance OWNER TO data_owner;

-- ---------------------------------------------------------------------------------------------
-- CRM source
-- ---------------------------------------------------------------------------------------------
CREATE TABLE crm.customers (
    customer_id       bigint PRIMARY KEY,
    full_name         varchar(255),
    phone             varchar(32),
    email             varchar(255),
    birth_date        date,
    passport_number   varchar(12),
    address           varchar(500),
    city              varchar(100),
    loyalty_card_no   varchar(16),
    segment           varchar(20),
    ltv_eur           numeric(12,2),
    marketing_consent boolean NOT NULL DEFAULT false,
    consent_date      date,
    created_at        timestamp NOT NULL,
    updated_at        timestamp NOT NULL,
    last_purchase_at  timestamp
);
COMMENT ON TABLE crm.customers IS 'Meridian Retail customers (CRM). Synthetic data.';
COMMENT ON COLUMN crm.customers.customer_id IS 'Customer id in the CRM';
COMMENT ON COLUMN crm.customers.full_name IS 'Full name';
COMMENT ON COLUMN crm.customers.phone IS 'Mobile phone, expected in E.164 (+<country><number>)';
COMMENT ON COLUMN crm.customers.email IS 'E-mail';
COMMENT ON COLUMN crm.customers.birth_date IS 'Date of birth';
COMMENT ON COLUMN crm.customers.passport_number IS 'Passport number (captured when a co-branded credit card is issued)';
COMMENT ON COLUMN crm.customers.address IS 'Delivery address';
COMMENT ON COLUMN crm.customers.city IS 'City';
COMMENT ON COLUMN crm.customers.loyalty_card_no IS 'Loyalty card number';
COMMENT ON COLUMN crm.customers.segment IS 'Segment: new / regular / vip / churn_risk';
COMMENT ON COLUMN crm.customers.ltv_eur IS 'Customer lifetime value, EUR';
COMMENT ON COLUMN crm.customers.marketing_consent IS 'Consent to marketing communications';
COMMENT ON COLUMN crm.customers.consent_date IS 'Date the consent was given';
COMMENT ON COLUMN crm.customers.created_at IS 'Registration timestamp';
COMMENT ON COLUMN crm.customers.updated_at IS 'Last modification timestamp';
COMMENT ON COLUMN crm.customers.last_purchase_at IS 'Last purchase timestamp';

CREATE TABLE crm.orders (
    order_id     bigint PRIMARY KEY,
    customer_id  bigint NOT NULL REFERENCES crm.customers(customer_id),
    order_ts     timestamp NOT NULL,
    amount_eur   numeric(12,2) NOT NULL,
    channel      varchar(20) NOT NULL,
    store_city   varchar(100)
);
COMMENT ON TABLE crm.orders IS 'Customer orders (CRM). Synthetic data.';
COMMENT ON COLUMN crm.orders.channel IS 'Channel: store / online / app';

-- Staging (empty until a load is approved) — the landing table of request DG-142.
CREATE TABLE staging.crm_customers_raw (LIKE crm.customers);
COMMENT ON TABLE staging.crm_customers_raw IS 'Raw load of crm.customers (empty until DG-142 is approved)';

ALTER TABLE crm.customers OWNER TO data_owner;
ALTER TABLE crm.orders OWNER TO data_owner;
ALTER TABLE staging.crm_customers_raw OWNER TO data_owner;
