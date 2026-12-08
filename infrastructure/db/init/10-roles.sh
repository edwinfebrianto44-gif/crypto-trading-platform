#!/bin/bash
# First-start initialisation for the TimescaleDB container (runs once, on an empty data volume).
# Creates two least-privilege roles:
#   crypto_intel_owner  owns the database objects and runs migrations (DDL)
#   crypto_intel_app    used by the services: read/write data, no DDL
# Passwords come from DB_OWNER_PASSWORD and DB_APP_PASSWORD and are passed as psql variables,
# so they never appear in the SQL text or the process list.
set -euo pipefail

: "${DB_OWNER_PASSWORD:?DB_OWNER_PASSWORD must be set}"
: "${DB_APP_PASSWORD:?DB_APP_PASSWORD must be set}"

psql -v ON_ERROR_STOP=1 \
  --username "$POSTGRES_USER" \
  --dbname "$POSTGRES_DB" \
  -v dbname="$POSTGRES_DB" \
  -v owner_pw="$DB_OWNER_PASSWORD" \
  -v app_pw="$DB_APP_PASSWORD" <<'SQL'
CREATE ROLE crypto_intel_owner LOGIN PASSWORD :'owner_pw';
CREATE ROLE crypto_intel_app LOGIN PASSWORD :'app_pw';

-- The owner role owns the database, which makes it the owner of the public schema
-- (pg_database_owner) and lets it create tables and hypertables there.
ALTER DATABASE :"dbname" OWNER TO crypto_intel_owner;
REVOKE ALL ON DATABASE :"dbname" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"dbname" TO crypto_intel_app;

GRANT USAGE ON SCHEMA public TO crypto_intel_app;
ALTER DEFAULT PRIVILEGES FOR ROLE crypto_intel_owner IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO crypto_intel_app;
ALTER DEFAULT PRIVILEGES FOR ROLE crypto_intel_owner IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO crypto_intel_app;
SQL
