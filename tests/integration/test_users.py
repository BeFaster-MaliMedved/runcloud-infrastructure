"""User Service end to end through Kong: provisioning, preferences, unavailability, isolation."""

from __future__ import annotations

import uuid

import httpx
import pytest


@pytest.fixture
def new_user(issue_token):
    def _headers(**claims: object) -> dict[str, str]:
        return {"Authorization": f"Bearer {issue_token(str(uuid.uuid4()), claims=claims)}"}

    return _headers


def test_onboarding_flow(gateway: httpx.Client, new_user) -> None:
    headers = new_user(name="Test Runner")

    profile = gateway.get("/api/users/v1/me", headers=headers)
    assert profile.status_code == 200
    assert profile.json()["display_name"] == "Test Runner"
    assert profile.json()["onboarding_completed"] is False

    preferences = gateway.put(
        "/api/users/v1/me/preferences",
        headers=headers,
        json={
            "experience_level": "intermediate",
            "training_days": [2, 4, 6],
            "long_run_day": 6,
            "weekly_run_count": 3,
        },
    )
    assert preferences.status_code == 200

    done = gateway.patch("/api/users/v1/me", headers=headers, json={"onboarding_completed": True})
    assert done.json()["onboarding_completed"] is True

    # Persisted: a fresh request (new connection, same identity) sees the stored values.
    assert gateway.get("/api/users/v1/me/preferences", headers=headers).json()["training_days"] == [
        2,
        4,
        6,
    ]


def test_unavailability_and_isolation(gateway: httpx.Client, new_user) -> None:
    alice, bob = new_user(), new_user()
    created = gateway.post(
        "/api/users/v1/me/unavailability",
        headers=alice,
        json={"start_date": "2027-08-01", "end_date": "2027-08-07", "reason": "Travel"},
    )
    assert created.status_code == 201
    period_id = created.json()["id"]

    assert gateway.get("/api/users/v1/me/unavailability", headers=bob).json() == []
    assert gateway.delete(f"/api/users/v1/me/unavailability/{period_id}", headers=bob).status_code == 404
    assert len(gateway.get("/api/users/v1/me/unavailability", headers=alice).json()) == 1

    overlap = gateway.post(
        "/api/users/v1/me/unavailability",
        headers=alice,
        json={"start_date": "2027-08-05", "end_date": "2027-08-09"},
    )
    assert overlap.status_code == 409


def test_validation_errors_are_reported(gateway: httpx.Client, new_user) -> None:
    response = gateway.put(
        "/api/users/v1/me/preferences",
        headers=new_user(),
        json={"training_days": [1, 3], "long_run_day": 5},
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
