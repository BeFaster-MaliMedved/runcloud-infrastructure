"""Kong: routing to all five services, error handling, CORS, admin API not exposed."""

from __future__ import annotations

import httpx
import pytest

from tests.integration.conftest import SERVICES, ServiceSpec

FRONTEND_ORIGIN = "http://localhost:3000"


@pytest.fixture(scope="module")
def client(gateway_url: str) -> httpx.Client:
    with httpx.Client(base_url=gateway_url, timeout=10) as client:
        yield client


@pytest.mark.parametrize("service", SERVICES, ids=lambda s: s.name)
def test_prefix_routes_to_correct_service(client: httpx.Client, service: ServiceSpec) -> None:
    response = client.get(f"{service.prefix}/")

    assert response.status_code == 200
    body = response.json()
    assert body["service"] == service.name
    assert body["docs_url"] == f"{service.prefix}/docs"


@pytest.mark.parametrize("service", SERVICES, ids=lambda s: s.name)
def test_health_endpoints_through_gateway(client: httpx.Client, service: ServiceSpec) -> None:
    live = client.get(f"{service.prefix}/health/live")
    ready = client.get(f"{service.prefix}/health/ready")

    assert live.status_code == 200
    assert ready.status_code == 200
    assert ready.json()["checks"]["database"]["status"] == "up"


@pytest.mark.parametrize("service", SERVICES, ids=lambda s: s.name)
def test_openapi_docs_through_gateway(client: httpx.Client, service: ServiceSpec) -> None:
    docs = client.get(f"{service.prefix}/docs")
    schema = client.get(f"{service.prefix}/openapi.json")

    assert docs.status_code == 200
    assert f"{service.prefix}/openapi.json" in docs.text
    assert schema.status_code == 200
    assert schema.json()["servers"] == [{"url": service.prefix}]


def test_unknown_api_prefix_returns_404(client: httpx.Client) -> None:
    response = client.get("/api/unknown/health/live")

    assert response.status_code == 404


def test_unknown_path_in_service_returns_json_404(client: httpx.Client) -> None:
    response = client.get("/api/users/no-such-endpoint")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_request_id_is_generated_and_propagated(client: httpx.Client) -> None:
    generated = client.get("/api/users/health/live")
    supplied = client.get("/api/users/health/live", headers={"X-Request-ID": "it-trace-1"})

    assert generated.headers.get("X-Request-ID")
    assert supplied.headers["X-Request-ID"] == "it-trace-1"


def test_cors_preflight_allows_frontend_origin(client: httpx.Client) -> None:
    response = client.options(
        "/api/progress/health/ready",
        headers={"Origin": FRONTEND_ORIGIN, "Access-Control-Request-Method": "GET"},
    )

    assert response.status_code in (200, 204)
    assert response.headers["Access-Control-Allow-Origin"] == FRONTEND_ORIGIN


def test_cors_rejects_unknown_origin(client: httpx.Client) -> None:
    response = client.get("/api/users/health/live", headers={"Origin": "http://evil.example"})

    assert response.headers.get("Access-Control-Allow-Origin") != "http://evil.example"


def test_admin_api_is_not_reachable_from_other_containers(gateway_url: str) -> None:
    admin_url = gateway_url.rsplit(":", 1)[0] + ":8001/"
    with pytest.raises(httpx.ConnectError):
        httpx.get(admin_url, timeout=3)


# ------------------------------------------------------------------ Milestone 2 hardening
def test_cors_preflight_allows_authorization_header(client: httpx.Client) -> None:
    response = client.options(
        "/api/users/v1/me",
        headers={
            "Origin": FRONTEND_ORIGIN,
            "Access-Control-Request-Method": "PUT",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )

    assert response.status_code == 200
    assert response.headers["Access-Control-Allow-Origin"] == FRONTEND_ORIGIN
    assert "Authorization" in response.headers["Access-Control-Allow-Headers"]


def test_rate_limit_headers_are_returned(client: httpx.Client) -> None:
    response = client.get("/api/users/health/live")

    assert response.headers["RateLimit-Limit"] == "600"
    assert int(response.headers["RateLimit-Remaining"]) < 600


def test_oversized_request_body_is_rejected(client: httpx.Client) -> None:
    response = client.put(
        "/api/users/v1/me/preferences",
        content=b"x" * (1024 * 1024 + 1),
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 413


@pytest.mark.parametrize("service", SERVICES, ids=lambda s: s.name)
def test_internal_endpoints_are_not_routed(client: httpx.Client, service: ServiceSpec) -> None:
    response = client.get(f"{service.prefix}/internal/anything")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
