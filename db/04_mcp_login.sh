#!/bin/bash
# Give the MCP server its database login. The password comes from the environment (.env), never
# from a file in the repository. mcp_gateway stays NOINHERIT: it can only SET ROLE to an agent role.
set -euo pipefail
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
     -v pw="$MCP_DB_PASSWORD" <<'EOSQL'
ALTER ROLE mcp_gateway LOGIN PASSWORD :'pw';
EOSQL
