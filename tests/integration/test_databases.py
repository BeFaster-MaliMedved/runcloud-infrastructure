"""PostgreSQL: databases exist, each service role reaches only its own database."""

from __future__ import annotations

import itertools

import psycopg
import pytest

from tests.integration.conftest import SERVICES, ServiceSpec, require_env


def connect(host: str, database: str, user: str, password: str) -> psycopg.Connection:
    return psycopg.connect(host=host, dbname=database, user=user, password=password, connect_timeout=5)


def test_all_service_databases_exist(postgres_host: str) -> None:
    with connect(
        postgres_host,
        "postgres",
        require_env("POSTGRES_SUPERUSER"),
        require_env("POSTGRES_SUPERUSER_PASSWORD"),
    ) as conn:
        rows = conn.execute("SELECT datname, pg_get_userbyid(datdba) FROM pg_database").fetchall()
        owners = dict(rows)
        privileges = dict(
            conn.execute(
                "SELECT rolname, rolsuper OR rolcreatedb OR rolcreaterole FROM pg_roles "
                "WHERE rolname LIKE '%\\_app'"
            ).fetchall()
        )

    for service in SERVICES:
        assert owners.get(service.database) == service.role
        assert privileges[service.role] is False, f"{service.role} must not have admin privileges"


@pytest.mark.parametrize("service", SERVICES, ids=lambda s: s.name)
def test_service_role_can_use_its_own_database(postgres_host: str, service: ServiceSpec) -> None:
    with connect(postgres_host, service.database, service.role, service.password) as conn:
        # Written by the service's own Alembic migration at startup.
        name = conn.execute("SELECT service_name FROM schema_info").fetchone()
        assert name == (service.name,)
        # The role owns its schema: it can create and drop objects.
        conn.execute("CREATE TABLE isolation_probe (id int)")
        conn.execute("DROP TABLE isolation_probe")


@pytest.mark.parametrize(
    ("service", "foreign"),
    [(a, b) for a, b in itertools.permutations(SERVICES, 2)],
    ids=lambda s: s.name,
)
def test_service_role_cannot_connect_to_another_service_database(
    postgres_host: str, service: ServiceSpec, foreign: ServiceSpec
) -> None:
    with pytest.raises(psycopg.OperationalError, match="permission denied for database"):
        connect(postgres_host, foreign.database, service.role, service.password)


@pytest.mark.parametrize("service", SERVICES, ids=lambda s: s.name)
def test_service_role_cannot_connect_to_maintenance_database(
    postgres_host: str, service: ServiceSpec
) -> None:
    with pytest.raises(psycopg.OperationalError, match="permission denied for database"):
        connect(postgres_host, "postgres", service.role, service.password)
