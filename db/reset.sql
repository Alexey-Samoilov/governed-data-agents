-- Reset the governance registry and the mart to the "before the demo" state.
-- Keeps the CRM data, roles, functions and request DG-142; removes everything the agents wrote.
--
--   make reset      (or: docker compose exec -T db psql -U meridian_admin -d meridian < db/reset.sql)
TRUNCATE governance.onboarding_decisions, governance.datasets, governance.column_catalog, governance.glossary,
         governance.data_contracts, governance.lineage_edges, governance.dq_rules, governance.dq_results,
         governance.access_policies, governance.dpo_reviews RESTART IDENTITY;
DROP TABLE IF EXISTS mart_marketing.customers;
UPDATE governance.onboarding_requests SET status = 'new' WHERE request_id = 'DG-142';
SELECT 'registry reset' AS status, (SELECT count(*) FROM governance.v_registry_log) AS registry_rows;
