"""AI Coach end to end, through Kong, with the REAL Training Plan, User and Activity services
(MOCK coach model: compose.test.yaml forces it, no LLM is called).

Plan -> chat with context -> natural-language change request -> proposal validated by the
Training Plan Service -> nothing changes until approval -> acceptance creates exactly one new
plan version (`plan.proposal_applied` on Kafka) -> duplicate acceptance is idempotent -> a
manual edit makes the next proposal stale -> rejection leaves the plan unchanged -> restore
works on top of an applied proposal. Feedback, isolation and the internal-endpoint boundary.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Callable
from datetime import date, timedelta

import httpx
import psycopg
import pytest
from runcloud_contracts import EventEnvelope

from tests.integration.test_training import TOPICS, Reader, wait_for

TRAINING = "/api/training/v1"
COACH = "/api/coach/v1"
TEST_TENANT = "11111111-2222-3333-4444-555555555555"


def _user(gateway: httpx.Client, issue_token: Callable[..., str]) -> tuple[str, dict[str, str]]:
    object_id = str(uuid.uuid4())
    headers = {"Authorization": f"Bearer {issue_token(object_id)}"}
    response = gateway.put(
        "/api/users/v1/me/preferences",
        headers=headers,
        json={
            "experience_level": "intermediate",
            "training_days": [2, 4, 6, 7],
            "long_run_day": 7,
            "weekly_run_count": 4,
        },
    )
    assert response.status_code == 200, response.text
    return f"{TEST_TENANT}:{object_id}", headers


def _plan(gateway: httpx.Client, headers: dict[str, str]) -> dict:
    race_date = date.today() + timedelta(weeks=8, days=3)
    race = gateway.post(
        f"{TRAINING}/races",
        headers=headers,
        json={
            "name": "Coach 10K",
            "distance": "10k",
            "race_date": race_date.isoformat(),
            "target_time_s": 3000,
        },
    )
    assert race.status_code == 201, race.text
    started = gateway.post(f"{TRAINING}/plans/generate", headers=headers, json={"time_zone": "UTC"})
    job = wait_for(
        lambda: gateway.get(f"{TRAINING}/plans/jobs/{started.json()['id']}", headers=headers).json(),
        lambda j: j["status"] in ("completed", "failed"),
        "generation",
    )
    assert job["status"] == "completed", job
    accepted = gateway.post(f"{TRAINING}/plans/drafts/{job['draft_id']}/accept", headers=headers, json={})
    assert accepted.status_code == 201, accepted.text
    return gateway.get(f"{TRAINING}/plans/active", headers=headers).json()


def _calendar(gateway: httpx.Client, headers: dict[str, str], plan: dict) -> list[dict]:
    start = date.today()
    return gateway.get(
        f"{TRAINING}/plans/{plan['id']}/calendar",
        headers=headers,
        params={"from": start.isoformat(), "to": (start + timedelta(days=20)).isoformat()},
    ).json()["workouts"]


def _ask(gateway: httpx.Client, headers: dict[str, str], conversation_id: str, text: str) -> dict:
    response = gateway.post(
        f"{COACH}/conversations/{conversation_id}/messages",
        headers=headers,
        json={"content": text, "client_message_id": str(uuid.uuid4()), "time_zone": "UTC"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _easy_day(workouts: list[dict], skip: set[str] = frozenset()) -> dict:  # type: ignore[assignment]
    return next(w for w in workouts if w["type"] == "easy" and w["editable"] and w["id"] not in skip)


def test_coach_proposal_workflow_through_the_gateway(
    gateway: httpx.Client, issue_token: Callable[..., str], kafka_bootstrap: str
) -> None:
    user_key, headers = _user(gateway, issue_token)
    plan = _plan(gateway, headers)
    workouts = _calendar(gateway, headers, plan)
    conversation = gateway.post(f"{COACH}/conversations", headers=headers, json={}).json()
    cid = conversation["id"]

    # Context: the coach explains the actual plan.
    week = _ask(gateway, headers, cid, "How many weeks until my race?")
    assert "Coach 10K" in week["assistant_message"]["content"]
    assert week["context"]["plan_id"] == plan["id"] and week["context"]["sources"]["plan"] == "ok"

    reader = Reader(kafka_bootstrap, TOPICS)
    try:
        easy = _easy_day(workouts)
        result = _ask(gateway, headers, cid, f"I can't run on {easy['date']}.")
        proposal = result["proposal"]
        assert proposal is not None, result["assistant_message"]
        assert proposal["status"] == "ready_for_review", proposal
        assert proposal["base_version"] == plan["version"]
        change = proposal["validation"]["changes"][0]
        assert change["workout_id"] == easy["id"] and change["before"]["date"] == easy["date"]
        # Nothing changes before approval.
        assert gateway.get(f"{TRAINING}/plans/active", headers=headers).json()["version"] == plan["version"]

        accepted = gateway.post(f"{COACH}/proposals/{proposal['id']}/accept", headers=headers)
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["status"] == "accepted"
        new_version = accepted.json()["applied_version"]
        assert new_version == plan["version"] + 1
        again = gateway.post(f"{COACH}/proposals/{proposal['id']}/accept", headers=headers)
        assert again.status_code == 200 and again.json()["applied_version"] == new_version
        assert gateway.get(f"{TRAINING}/plans/active", headers=headers).json()["version"] == new_version
        versions = gateway.get(f"{TRAINING}/plans/{plan['id']}/versions", headers=headers).json()
        assert versions[0]["event_type"] == "plan.proposal_applied"
        assert "AI Coach proposal applied" in versions[0]["description"]

        messages = reader.read_until(
            lambda ms: any(
                m.key() == user_key.encode()
                and EventEnvelope.from_json_bytes(m.value()).event_type == "plan.proposal_applied"
                for m in ms
            )
        )
        event = next(
            EventEnvelope.from_json_bytes(m.value())
            for m in messages
            if m.key() == user_key.encode()
            and EventEnvelope.from_json_bytes(m.value()).event_type == "plan.proposal_applied"
        )
        assert event.payload["proposal_id"] == proposal["id"]
        assert event.payload["conversation_id"] == cid
        assert event.payload["origin"] == "ai_coach"
        assert event.payload["previous_version"] == plan["version"]
    finally:
        reader.close()

    # A manual edit after a proposal makes it stale: it is never applied over the edit.
    workouts = _calendar(gateway, headers, plan)
    target = _easy_day(workouts, {easy["id"]})
    second = _ask(gateway, headers, cid, f"I can't run on {target['date']}.")["proposal"]
    assert second["status"] == "ready_for_review"
    other = _easy_day(workouts, {easy["id"], target["id"]})
    edit = gateway.patch(
        f"{TRAINING}/plans/{plan['id']}/workouts/{other['id']}",
        headers=headers,
        json={"expected_version": new_version, "title": "My own change"},
    )
    assert edit.status_code == 200, edit.text
    stale = gateway.post(f"{COACH}/proposals/{second['id']}/accept", headers=headers)
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "proposal_stale"
    assert gateway.get(f"{TRAINING}/plans/active", headers=headers).json()["version"] == new_version + 1

    # Rejection changes nothing.
    third = _ask(gateway, headers, cid, f"I can't run on {target['date']}.")["proposal"]
    assert (
        gateway.post(f"{COACH}/proposals/{third['id']}/reject", headers=headers).json()["status"]
        == "rejected"
    )
    assert gateway.get(f"{TRAINING}/plans/active", headers=headers).json()["version"] == new_version + 1

    # Undo through the existing restore: back to the version before the AI change.
    restored = gateway.post(
        f"{TRAINING}/plans/{plan['id']}/restore",
        headers=headers,
        json={"version": plan["version"], "expected_version": new_version + 1},
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()["version"] == new_version + 2
    workout = gateway.get(f"{TRAINING}/plans/{plan['id']}/workouts/{easy['id']}", headers=headers).json()
    assert workout["date"] == easy["date"]

    # History is kept and ordered.
    history = gateway.get(f"{COACH}/conversations/{cid}/messages", headers=headers).json()["items"]
    assert [m["role"] for m in history[:2]] == ["user", "assistant"]
    assert len(history) == 8


def test_feedback_isolation_and_boundaries(gateway: httpx.Client, issue_token: Callable[..., str]) -> None:
    _, alice = _user(gateway, issue_token)
    _, bob = _user(gateway, issue_token)
    activity = gateway.post(
        "/api/activities/v1/activities/manual",
        headers=alice,
        json={
            "local_date": (date.today() - timedelta(days=1)).isoformat(),
            "start_time": "07:00",
            "distance_m": 8000,
            "duration_s": 2700,
        },
    )
    assert activity.status_code == 201, activity.text
    activity_id = activity.json()["id"]
    body = {"activity_id": activity_id, "perceived_exertion": 7, "felt": "harder", "comment": "Windy"}
    created = gateway.post(f"{COACH}/feedback", headers=alice, json=body)
    assert created.status_code == 201, created.text
    assert created.json()["activity_date"] == (date.today() - timedelta(days=1)).isoformat()
    # Bob cannot attach feedback to Alice's activity or see hers.
    assert gateway.post(f"{COACH}/feedback", headers=bob, json=body).status_code == 404
    assert gateway.get(f"{COACH}/feedback", headers=bob).json()["total"] == 0

    conversation = gateway.post(f"{COACH}/conversations", headers=alice, json={"title": "Mine"}).json()
    assert gateway.get(f"{COACH}/conversations/{conversation['id']}", headers=bob).status_code == 404
    assert gateway.get(f"{COACH}/conversations").status_code == 401
    # No active plan: the coach says so instead of inventing one.
    answer = _ask(gateway, alice, conversation["id"], "What is my plan for this week?")
    assert "don't have an active training plan" in answer["assistant_message"]["content"]

    # The internal proposal API is not reachable through the gateway, and inside the network it
    # needs the coach's secret in addition to a user token.
    assert (
        gateway.post("/api/training/internal/v1/proposals/validate", headers=alice, json={}).status_code
        == 404
    )
    direct = httpx.post(
        "http://training-service:8000/internal/v1/proposals/validate", headers=alice, json={}, timeout=10
    )
    assert direct.status_code == 401
    token = os.environ.get("COACH_INTERNAL_TOKEN")
    if token:
        no_user = httpx.post(
            "http://training-service:8000/internal/v1/proposals/validate",
            headers={"X-Internal-Token": token},
            json={},
            timeout=10,
        )
        assert no_user.status_code == 401


@pytest.mark.parametrize(
    "table", ["conversations", "chat_messages", "workout_feedback", "plan_change_proposals"]
)
def test_coach_tables_live_only_in_coach_db(table: str) -> None:
    host = os.environ["POSTGRES_HOST"]
    with psycopg.connect(
        host=host, dbname="coach_db", user="coach_app", password=os.environ["COACH_DB_PASSWORD"]
    ) as connection:
        assert connection.execute(f"SELECT to_regclass('{table}')").fetchone()[0] == table
    with psycopg.connect(
        host=host, dbname="training_db", user="training_app", password=os.environ["TRAINING_DB_PASSWORD"]
    ) as connection:
        assert connection.execute(f"SELECT to_regclass('{table}')").fetchone()[0] is None
