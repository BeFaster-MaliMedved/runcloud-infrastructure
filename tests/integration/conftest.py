from __future__ import annotations

import os
from dataclasses import dataclass

import httpx
import pytest


@dataclass(frozen=True)
class ServiceSpec:
    name: str
    prefix: str
    database: str
    role: str
    password_variable: str

    @property
    def password(self) -> str:
        return require_env(self.password_variable)


SERVICES = [
    ServiceSpec("user-service", "/api/users", "user_db", "user_app", "USER_DB_PASSWORD"),
    ServiceSpec("activity-service", "/api/activities", "activity_db", "activity_app", "ACTIVITY_DB_PASSWORD"),
    ServiceSpec("training-service", "/api/training", "training_db", "training_app", "TRAINING_DB_PASSWORD"),
    ServiceSpec("coach-service", "/api/coach", "coach_db", "coach_app", "COACH_DB_PASSWORD"),
    ServiceSpec("progress-service", "/api/progress", "progress_db", "progress_app", "PROGRESS_DB_PASSWORD"),
]


def require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        pytest.fail(f"{name} is not set; run via `make test-integration` (docker compose profile 'test')")
    return value


@pytest.fixture(scope="session")
def gateway_url() -> str:
    return require_env("GATEWAY_URL").rstrip("/")


@pytest.fixture(scope="session")
def postgres_host() -> str:
    return require_env("POSTGRES_HOST")


@pytest.fixture(scope="session")
def kafka_bootstrap() -> str:
    return require_env("KAFKA_BOOTSTRAP_SERVERS")


@pytest.fixture(scope="session")
def test_idp_url() -> str:
    return require_env("TEST_IDP_URL").rstrip("/")


@pytest.fixture(scope="session")
def issue_token(test_idp_url: str):
    """Signed access token from the TEST-ONLY identity provider (compose.test.yaml)."""

    def _issue(object_id: str | None = None, **body: object) -> str:
        payload = {"object_id": object_id, **body}
        response = httpx.post(f"{test_idp_url}/token", json=payload, timeout=10)
        response.raise_for_status()
        return response.json()["access_token"]

    return _issue


@pytest.fixture(scope="session")
def gateway(gateway_url: str):
    with httpx.Client(base_url=gateway_url, timeout=10) as client:
        yield client
