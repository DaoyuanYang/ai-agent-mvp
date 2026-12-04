#!/bin/sh
# Runs once on an empty database volume (docker-entrypoint-initdb.d).
set -eu

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<-EOSQL
    CREATE EXTENSION IF NOT EXISTS vector;
    CREATE EXTENSION IF NOT EXISTS pg_trgm;
    CREATE EXTENSION IF NOT EXISTS pgcrypto;

    CREATE ROLE app_rw LOGIN PASSWORD '${APP_DB_PASSWORD:?APP_DB_PASSWORD required}';
    CREATE ROLE agent_readonly LOGIN PASSWORD '${RO_DB_PASSWORD:?RO_DB_PASSWORD required}';

    GRANT ALL PRIVILEGES ON DATABASE ${POSTGRES_DB} TO app_rw;
    GRANT USAGE, CREATE ON SCHEMA public TO app_rw;
    GRANT USAGE ON SCHEMA public TO agent_readonly;
    GRANT CONNECT ON DATABASE ${POSTGRES_DB} TO agent_readonly;
EOSQL
