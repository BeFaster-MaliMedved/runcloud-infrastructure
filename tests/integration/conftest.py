from __future__ import annotations

import os
from dataclasses import dataclass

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
