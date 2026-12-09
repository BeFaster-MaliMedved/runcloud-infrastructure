#!/bin/bash
# Creates one database and one application role per RunCloud service.
#
# Runs automatically (as the PostgreSQL superuser) the first time the postgres container starts
# with an empty data volume. It is idempotent, so it can be re-run safely against an existing
# cluster:  make db-init
#
# Isolation model:
#   * each <service>_app role owns exactly one database (<service>_db),
#   * CONNECT is revoked from PUBLIC on every database, so a role can only connect to the
#     database it owns (the superuser excepted),
#   * application roles are NOSUPERUSER NOCREATEDB NOCREATEROLE.
set -euo pipefail

: "${POSTGRES_USER:?}"

psql_admin() {
    psql -v ON_ERROR_STOP=1 --no-psqlrc --quiet --username "$POSTGRES_USER" --dbname postgres "$@"
}

create_service_database() {
    local database="$1" role="$2" password="$3"
    echo "runcloud-init: ensuring role '${role}' and database '${database}'"
    psql_admin -v db="$database" -v role="$role" -v password="$password" <<'SQL'
SELECT format('CREATE ROLE %I LOGIN', :'role')
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'role') \gexec
SELECT format('ALTER ROLE %I WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD %L',
              :'role', :'password') \gexec
SELECT format('CREATE DATABASE %I OWNER %I', :'db', :'role')
 WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = :'db') \gexec
SELECT format('REVOKE ALL ON DATABASE %I FROM PUBLIC', :'db') \gexec
SELECT format('GRANT CONNECT, TEMPORARY ON DATABASE %I TO %I', :'db', :'role') \gexec
SQL
}

create_service_database user_db     user_app     "${USER_DB_PASSWORD:?USER_DB_PASSWORD is required}"
create_service_database activity_db activity_app "${ACTIVITY_DB_PASSWORD:?ACTIVITY_DB_PASSWORD is required}"
create_service_database training_db training_app "${TRAINING_DB_PASSWORD:?TRAINING_DB_PASSWORD is required}"
create_service_database coach_db    coach_app    "${COACH_DB_PASSWORD:?COACH_DB_PASSWORD is required}"
create_service_database progress_db progress_app "${PROGRESS_DB_PASSWORD:?PROGRESS_DB_PASSWORD is required}"

# Application roles must not use the maintenance databases either.
psql_admin <<'SQL'
REVOKE CONNECT ON DATABASE postgres FROM PUBLIC;
REVOKE CONNECT ON DATABASE template1 FROM PUBLIC;
SQL

echo "runcloud-init: service databases ready"
