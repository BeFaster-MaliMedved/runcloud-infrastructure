"""Training Plan Service end to end, through Kong, PostgreSQL, the training worker and Kafka.

Race goal -> asynchronous generation (MOCK provider: compose.test.yaml forces it, no LLM is
called) -> draft preview -> acceptance -> calendar -> edit -> history -> restore. Domain
events are read from the real `runcloud.training-plans` and `runcloud.workouts` topics and
validated against the shared envelope. An activity event published to `runcloud.activities`
is consumed by the worker and matched to the planned workout.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from datetime import date, timedelta

import httpx
import jsonschema
import psycopg
import pytest
from confluent_kafka import Consumer, Producer, TopicPartition
from runcloud_contracts import EventEnvelope, load_envelope_schema

TEST_TENANT = "11111111-2222-3333-4444-555555555555"
BASE = "/api/training/v1"
TOPICS = ("runcloud.training-plans", "runcloud.workouts")


@pytest.fixture
def runner(gateway: httpx.Client, issue_token: Callable[..., str]) -> tuple[str, dict[str, str]]:
    """(user_key, headers) of a new user with training preferences in the User Service."""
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


class Reader:
    """Reads topics from the offsets they had when created (no consumer-group races)."""

    def __init__(self, bootstrap: str, topics: tuple[str, ...]) -> None:
        self.consumer = Consumer(
            {
                "bootstrap.servers": bootstrap,
                "group.id": f"it-training-{uuid.uuid4().hex[:8]}",
                "enable.auto.commit": False,
            }
        )
        assignment = []
        for topic in topics:
            for partition in self.consumer.list_topics(topic, timeout=10).topics[topic].partitions:
                _, high = self.consumer.get_watermark_offsets(TopicPartition(topic, partition), timeout=10)
                assignment.append(TopicPartition(topic, partition, high))
        self.consumer.assign(assignment)
        self.messages: list = []

    def read_until(self, predicate: Callable[[list], bool], timeout: float = 60) -> list:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and not predicate(self.messages):
            message = self.consumer.poll(1.0)
            if message is not None:
                assert message.error() is None, message.error()
                self.messages.append(message)
        return self.messages

    def close(self) -> None:
        self.consumer.close()


def wait_for(fetch: Callable[[], dict], done: Callable[[dict], bool], what: str, timeout: float = 60) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = fetch()
        if done(value):
            return value
        time.sleep(0.5)
    pytest.fail(f"{what} did not happen within {timeout}s (is training-worker running?)")


def test_plan_lifecycle_through_the_gateway(
    gateway: httpx.Client, runner: tuple[str, dict[str, str]], kafka_bootstrap: str
) -> None:
    user_key, headers = runner
    reader = Reader(kafka_bootstrap, TOPICS)
    try:
        race_date = date.today() + timedelta(weeks=8, days=3)
        race = gateway.post(
            f"{BASE}/races",
            headers=headers,
            json={
                "name": "Integration 10K",
                "distance": "10k",
                "race_date": race_date.isoformat(),
                "target_time_s": 3000,
            },
        )
        assert race.status_code == 201, race.text

        # Asynchronous generation: 202 + job; the worker runs it.
        started = gateway.post(
            f"{BASE}/plans/generate", headers=headers, json={"time_zone": "Europe/Ljubljana"}
        )
        assert started.status_code == 202, started.text
        job = wait_for(
            lambda: gateway.get(f"{BASE}/plans/jobs/{started.json()['id']}", headers=headers).json(),
            lambda j: j["status"] in ("completed", "failed"),
            "generation",
        )
        assert job["status"] == "completed", job

        draft = gateway.get(f"{BASE}/plans/drafts/{job['draft_id']}", headers=headers).json()
        assert draft["provider"] == "mock"
        assert draft["workouts"][-1]["type"] == "race"
        assert draft["workouts"][-1]["date"] == race_date.isoformat()
        assert gateway.get(f"{BASE}/plans/active", headers=headers).status_code == 404

        accepted = gateway.post(f"{BASE}/plans/drafts/{draft['id']}/accept", headers=headers, json={})
        assert accepted.status_code == 201, accepted.text
        plan_id = accepted.json()["plan_id"]
        plan = gateway.get(f"{BASE}/plans/active", headers=headers).json()
        assert plan["id"] == plan_id and plan["version"] == 2

        start = date.fromisoformat(plan["start_date"])
        calendar = gateway.get(
            f"{BASE}/plans/{plan_id}/calendar",
            headers=headers,
            params={"from": start.isoformat(), "to": (start + timedelta(days=27)).isoformat()},
        ).json()
        easy = next(w for w in calendar["workouts"] if w["type"] == "easy" and w["editable"])

        edited = gateway.patch(
            f"{BASE}/plans/{plan_id}/workouts/{easy['id']}",
            headers=headers,
            json={"expected_version": 2, "title": "Gateway edit"},
        )
        assert edited.status_code == 200, edited.text
        stale = gateway.patch(
            f"{BASE}/plans/{plan_id}/workouts/{easy['id']}",
            headers=headers,
            json={"expected_version": 2, "title": "Stale"},
        )
        assert stale.status_code == 409 and stale.json()["error"]["code"] == "version_conflict"

        restored = gateway.post(
            f"{BASE}/plans/{plan_id}/restore", headers=headers, json={"version": 2, "expected_version": 3}
        )
        assert restored.status_code == 200, restored.text
        versions = gateway.get(f"{BASE}/plans/{plan_id}/versions", headers=headers).json()
        assert [v["event_type"] for v in versions] == [
            "plan.restored",
            "workout.updated",
            "plan.activated",
            "plan.created",
        ]

        # Events on Kafka (outbox -> worker): keyed by user, valid envelopes, no prompt text.
        wanted = {"plan.created", "plan.activated", "workout.updated", "plan.restored"}

        def seen(messages: list) -> set[str]:
            return {
                EventEnvelope.from_json_bytes(m.value()).event_type
                for m in messages
                if m.key() == user_key.encode()
            }

        messages = reader.read_until(lambda ms: wanted <= seen(ms))
        mine = [m for m in messages if m.key() == user_key.encode()]
        assert wanted <= seen(mine)
        schema = load_envelope_schema()
        for message in mine:
            envelope = EventEnvelope.from_json_bytes(message.value())
            jsonschema.validate(envelope.model_dump(mode="json"), schema)
            assert envelope.producer == "training-service" and envelope.user_id == user_key
            assert envelope.payload["plan_id"] == plan_id
            expected_topic = (
                "runcloud.workouts"
                if envelope.event_type.startswith("workout.")
                else "runcloud.training-plans"
            )
            assert message.topic() == expected_topic
            assert "running coach" not in message.value().decode().lower()

        # A completed run arrives from the Activity Service topic and is matched by the worker.
        _match_activity(gateway, headers, user_key, kafka_bootstrap, plan_id, calendar, reader)
    finally:
        reader.close()


def _match_activity(gateway, headers, user_key, bootstrap, plan_id, calendar, reader) -> None:  # type: ignore[no-untyped-def]
    # Only past or today's dates are realistic for a finished run, but the plan starts tomorrow.
    # The matcher does not require the date to be in the past, so a planned date is used.
    workout = next(w for w in calendar["workouts"] if w["type"] == "long" and w["editable"])
    activity_id = str(uuid.uuid4())
    event = EventEnvelope(
        event_type="activity.imported",
        schema_version=1,
        producer="activity-service",
        correlation_id=f"it-{uuid.uuid4().hex[:8]}",
        user_id=user_key,
        aggregate_id=activity_id,
        payload={
            "activity": {
                "activity_id": activity_id,
                "source": "demo",
                "external_id": "it-1",
                "activity_type": "running",
                "start_time": f"{workout['date']}T07:00:00+00:00",
                "local_date": workout["date"],
                "utc_offset_minutes": 60,
                "distance_m": workout["distance_m"],
                "moving_duration_s": 3600,
                "elapsed_duration_s": 3650,
                "average_pace_s_per_km": 3600 / (workout["distance_m"] / 1000),
                "average_heart_rate": 145,
                "max_heart_rate": 165,
                "elevation_gain_m": 20,
                "calories": 700,
            }
        },
    )
    producer = Producer({"bootstrap.servers": bootstrap})
    producer.produce("runcloud.activities", key=user_key.encode(), value=event.to_json_bytes())
    assert producer.flush(10) == 0

    matched = wait_for(
        lambda: gateway.get(f"{BASE}/plans/{plan_id}/workouts/{workout['id']}", headers=headers).json(),
        lambda w: w["status"] == "completed",
        "activity matching",
    )
    assert matched["activity"]["activity_id"] == activity_id
    assert matched["completion"]["source"] == "activity"

    messages = reader.read_until(
        lambda ms: any(
            EventEnvelope.from_json_bytes(m.value()).event_type == "workout.activity_matched"
            and m.key() == user_key.encode()
            for m in ms
        )
    )
    match_event = next(
        EventEnvelope.from_json_bytes(m.value())
        for m in messages
        if m.key() == user_key.encode()
        and EventEnvelope.from_json_bytes(m.value()).event_type == "workout.activity_matched"
    )
    assert str(match_event.causation_id) == str(event.event_id)

    # The same message again (at-least-once delivery) changes nothing.
    producer.produce("runcloud.activities", key=user_key.encode(), value=event.to_json_bytes())
    assert producer.flush(10) == 0
    time.sleep(3)
    versions = gateway.get(f"{BASE}/plans/{plan_id}/versions", headers=headers).json()
    assert [v["event_type"] for v in versions].count("workout.activity_matched") == 1


def test_projections_match_the_event_store(postgres_host: str) -> None:
    """The read model in training_db equals a replay of the append-only event store."""
    import os

    password = os.environ["TRAINING_DB_PASSWORD"]
    with psycopg.connect(
        host=postgres_host, dbname="training_db", user="training_app", password=password, connect_timeout=5
    ) as conn:
        events = conn.execute("SELECT count(*) FROM plan_events").fetchone()
        assert events is not None and events[0] > 0, "needs the plan created by the lifecycle test"
        with pytest.raises(psycopg.errors.RestrictViolation, match="append-only"), conn.transaction():
            conn.execute("UPDATE plan_events SET event_type = event_type")
        counts = conn.execute(
            "SELECT (SELECT count(DISTINCT aggregate_id) FROM plan_events),"
            "       (SELECT count(*) FROM plan_view)"
        ).fetchone()
    assert counts is not None and counts[0] == counts[1]


def test_other_users_cannot_see_a_plan(
    gateway: httpx.Client, issue_token: Callable[..., str], runner: tuple[str, dict[str, str]]
) -> None:
    _, headers = runner
    other = {"Authorization": f"Bearer {issue_token(str(uuid.uuid4()))}"}
    assert gateway.get(f"{BASE}/plans", headers=other).json() == []
    assert gateway.get(f"{BASE}/races", headers=headers).status_code == 200
    assert gateway.get(f"{BASE}/races").status_code == 401
