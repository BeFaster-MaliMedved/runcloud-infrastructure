"""Activity Service end to end, through Kong, PostgreSQL, the worker and Kafka.

Uses the demo data source (no Garmin account or network access to Garmin). Events are read
from the real `runcloud.activities` topic, starting at the offsets recorded before the test,
and validated against the shared envelope (Pydantic model and JSON Schema).
"""

from __future__ import annotations

import json
import os
import time
import uuid
from collections.abc import Callable
from datetime import date, timedelta

import httpx
import jsonschema
import pytest
from confluent_kafka import Consumer, TopicPartition
from runcloud_contracts import EventEnvelope, load_envelope_schema

TOPIC = "runcloud.activities"
TEST_TENANT = "11111111-2222-3333-4444-555555555555"
ACTIVITY_SERVICE_INTERNAL_URL = "http://activity-service:8000"
BASE = "/api/activities/v1"


@pytest.fixture
def user(issue_token: Callable[..., str]) -> tuple[str, dict[str, str]]:
    """(user_key, auth headers) of a new user."""
    object_id = str(uuid.uuid4())
    return f"{TEST_TENANT}:{object_id}", {"Authorization": f"Bearer {issue_token(object_id)}"}


def wait_for_job(gateway: httpx.Client, headers: dict[str, str], job_id: str, timeout: float = 60) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = gateway.get(f"{BASE}/sync/{job_id}", headers=headers).json()
        if job["status"] in ("completed", "failed"):
            return job
        time.sleep(0.5)
    pytest.fail(f"sync job {job_id} did not finish within {timeout}s (is activity-worker running?)")


class TopicReader:
    """Reads a topic from the offsets it had when created (no consumer-group races)."""

    def __init__(self, bootstrap: str) -> None:
        self.consumer = Consumer(
            {
                "bootstrap.servers": bootstrap,
                "group.id": f"it-activities-{uuid.uuid4().hex[:8]}",
                "enable.auto.commit": False,
            }
        )
        partitions = self.consumer.list_topics(TOPIC, timeout=10).topics[TOPIC].partitions
        self.start = []
        for partition in partitions:
            _, high = self.consumer.get_watermark_offsets(TopicPartition(TOPIC, partition), timeout=10)
            self.start.append(TopicPartition(TOPIC, partition, high))
        self.consumer.assign(self.start)

    def read_until(self, predicate: Callable[[list], bool], timeout: float = 60) -> list:
        messages: list = []
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and not predicate(messages):
            message = self.consumer.poll(1.0)
            if message is None:
                continue
            assert message.error() is None, message.error()
            messages.append(message)
        return messages

    def close(self) -> None:
        self.consumer.close()


@pytest.fixture
def topic_reader(kafka_bootstrap: str):
    reader = TopicReader(kafka_bootstrap)
    yield reader
    reader.close()


def test_demo_connection_syncs_activities_and_publishes_valid_events(
    gateway: httpx.Client, user: tuple[str, dict[str, str]], topic_reader: TopicReader
) -> None:
    user_key, headers = user

    connection = gateway.post(f"{BASE}/connection", json={"provider": "demo"}, headers=headers)
    assert connection.status_code == 200, connection.text
    assert connection.json()["demo"] is True
    job = wait_for_job(gateway, headers, connection.json()["active_job_id"])

    assert job["status"] == "completed", job
    assert job["imported_count"] > 0
    page = gateway.get(f"{BASE}/activities?page_size=100", headers=headers).json()
    assert page["total"] == job["imported_count"]
    assert {a["source"] for a in page["items"]} == {"demo"}

    def mine(messages: list) -> list:
        return [m for m in messages if m.key() == user_key.encode()]

    messages = mine(
        topic_reader.read_until(
            lambda ms: any(
                dict(m.headers() or [])["event_type"] == b"activity.sync.completed" for m in mine(ms)
            )
        )
    )
    schema = load_envelope_schema()
    envelopes = []
    for message in messages:
        raw = json.loads(message.value())
        jsonschema.validate(raw, schema)
        envelope = EventEnvelope.from_json_bytes(message.value())
        assert dict(message.headers())["event_id"].decode() == str(envelope.event_id)
        envelopes.append(envelope)
    types = [e.event_type for e in envelopes]
    assert types.count("activity.imported") == job["imported_count"]
    assert types[-1] == "activity.sync.completed"
    assert {e.user_id for e in envelopes} == {user_key}
    assert {e.producer for e in envelopes} == {"activity-service"}
    assert len({e.correlation_id for e in envelopes}) == 1
    imported_ids = {e.aggregate_id for e in envelopes if e.event_type == "activity.imported"}
    assert imported_ids == {a["id"] for a in page["items"]}


def test_manual_activity_events_and_read_only_imports(
    gateway: httpx.Client, user: tuple[str, dict[str, str]], topic_reader: TopicReader
) -> None:
    user_key, headers = user
    body = {
        "local_date": (date.today() - timedelta(days=1)).isoformat(),
        "start_time": "07:15",
        "distance_m": 8000,
        "duration_s": 2640,
    }

    created = gateway.post(f"{BASE}/activities/manual", json=body, headers=headers)
    assert created.status_code == 201, created.text
    activity_id = created.json()["id"]
    assert created.json()["average_pace_s_per_km"] == 330.0
    assert gateway.delete(f"{BASE}/activities/{activity_id}", headers=headers).status_code == 204

    messages = topic_reader.read_until(lambda ms: sum(m.key() == user_key.encode() for m in ms) >= 2)
    events = [EventEnvelope.from_json_bytes(m.value()) for m in messages if m.key() == user_key.encode()]
    assert [e.event_type for e in events] == ["activity.imported", "activity.deleted"]
    assert {e.aggregate_id for e in events} == {activity_id}
    assert events[0].payload["activity"]["source"] == "manual"


def test_activities_are_isolated_between_users(
    gateway: httpx.Client, issue_token: Callable[..., str]
) -> None:
    alice = {"Authorization": f"Bearer {issue_token(str(uuid.uuid4()))}"}
    bob = {"Authorization": f"Bearer {issue_token(str(uuid.uuid4()))}"}
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    body = {"local_date": yesterday, "distance_m": 5000, "duration_s": 1500}
    activity_id = gateway.post(f"{BASE}/activities/manual", json=body, headers=alice).json()["id"]

    assert gateway.get(f"{BASE}/activities/{activity_id}", headers=bob).status_code == 404
    assert gateway.delete(f"{BASE}/activities/{activity_id}", headers=bob).status_code == 404
    assert gateway.get(f"{BASE}/activities", headers=bob).json()["total"] == 0
    assert gateway.get(f"{BASE}/activities/{activity_id}", headers=alice).status_code == 200


def test_activity_endpoints_require_a_token(gateway: httpx.Client) -> None:
    for path in ("/activities", "/connection", "/sync/history"):
        assert gateway.get(f"{BASE}{path}").status_code == 401


def test_internal_trigger_is_not_reachable_through_the_gateway(gateway: httpx.Client) -> None:
    token = {"X-Internal-Token": os.environ.get("INTERNAL_SERVICE_TOKEN", "x")}

    for path in ("/api/activities/internal/v1/sync/scheduled", "/api/activities/internal"):
        assert gateway.post(path, headers=token).status_code == 404


def test_internal_trigger_works_inside_the_network_with_the_service_token(
    gateway: httpx.Client, user: tuple[str, dict[str, str]]
) -> None:
    _, headers = user
    connection = gateway.post(f"{BASE}/connection", json={"provider": "demo"}, headers=headers).json()
    wait_for_job(gateway, headers, connection["active_job_id"])
    url = f"{ACTIVITY_SERVICE_INTERNAL_URL}/internal/v1/sync/scheduled"

    assert httpx.post(url, timeout=10).status_code == 401
    assert httpx.post(url, headers={"X-Internal-Token": "wrong" * 8}, timeout=10).status_code == 401
    token = os.environ.get("INTERNAL_SERVICE_TOKEN")
    if not token:
        pytest.fail("INTERNAL_SERVICE_TOKEN is not set; run via `make test-integration`")
    result = httpx.post(url, headers={"X-Internal-Token": token}, timeout=30)

    assert result.status_code == 200, result.text
    assert result.json()["queued"] + result.json()["already_active"] >= 1
    history = gateway.get(f"{BASE}/sync/history", headers=headers).json()
    assert history[0]["sync_type"] == "scheduled"
    assert wait_for_job(gateway, headers, history[0]["id"])["status"] == "completed"
