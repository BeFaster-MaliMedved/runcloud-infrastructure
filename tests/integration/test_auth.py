"""Authentication through Kong: bearer forwarding and token validation in every service.

Tokens come from the TEST-ONLY identity provider that compose.test.yaml wires in; the same
code path validates real Microsoft Entra External ID tokens in normal operation.
"""

from __future__ import annotations

import uuid

import httpx
import pytest

from tests.integration.conftest import SERVICES, ServiceSpec


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize("service", SERVICES, ids=lambda s: s.name)
def test_protected_endpoint_requires_token(gateway: httpx.Client, service: ServiceSpec) -> None:
    response = gateway.get(f"{service.prefix}/v1/auth/whoami")

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"].startswith("Bearer")
    assert response.headers["X-Request-ID"]


@pytest.mark.parametrize("service", SERVICES, ids=lambda s: s.name)
def test_bearer_token_is_forwarded_and_validated(
    gateway: httpx.Client, issue_token, service: ServiceSpec
) -> None:
    object_id = str(uuid.uuid4())

    response = gateway.get(f"{service.prefix}/v1/auth/whoami", headers=bearer(issue_token(object_id)))

    assert response.status_code == 200
    assert response.json()["object_id"] == object_id


def test_expired_token_is_rejected(gateway: httpx.Client, issue_token) -> None:
    response = gateway.get("/api/users/v1/me", headers=bearer(issue_token(expires_in=-120)))

    assert response.status_code == 401
    assert response.json()["error"]["message"] == "Token has expired."


def test_tampered_token_is_rejected(gateway: httpx.Client, issue_token) -> None:
    header, payload, signature = issue_token().split(".")
    forged = f"{header}.{payload}.{signature[:-4]}AAAA"

    assert gateway.get("/api/users/v1/me", headers=bearer(forged)).status_code == 401


def test_token_without_scope_is_forbidden(gateway: httpx.Client, issue_token) -> None:
    response = gateway.get("/api/users/v1/me", headers=bearer(issue_token(scopes=["openid"])))

    assert response.status_code == 403


def test_app_only_token_is_rejected(gateway: httpx.Client, issue_token) -> None:
    token = issue_token(claims={"idtyp": "app"})

    assert gateway.get("/api/users/v1/me", headers=bearer(token)).status_code == 401
