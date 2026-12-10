"""Progress Service end to end: real Activity / Training Plan services -> Kafka -> progress-worker
-> progress_db -> GraphQL through Kong; plus the Activity Service gRPC API with the Progress
Service's credentials (generated from contracts/proto at test time).

Projections are eventually consistent, so every assertion polls GraphQL until the worker has
caught up (bounded)."""

from __future__ import annotations

import os
import sys
import time
import uuid
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path

import httpx
import pytest
from confluent_kafka import Producer
from runcloud_contracts import EventEnvelope

TEST_TENANT = "11111111-2222-3333-4444-555555555555"
GRAPHQL = "/api/progress/graphql"
ACTIVITIES = "/api/activities/v1/activities"
TRAINING = "/api/training/v1"
PROTO_DIR = Path(__file__).resolve().parents[2] / "contracts" / "proto" / "runcloud" / "activity" / "v1"

WEEKS = """
query($from: Date!, $to: Date!) {
  weeklyProgress(from: $from, to: $to) { weekStart runCount distanceM movingDurationS averagePaceSPerKm }
  monthlyProgress(from: $from, to: $to) { year month runCount distanceM }
  activities(from: $from, to: $to, limit: 10) { total items { activityId distanceM paceSPerKm } }
  syncStatus { state lastProcessedAt }
}
"""


def gql(gateway: httpx.Client, headers: dict[str, str], query: str, variables: dict | None = None) -> dict:
    response = gateway.post(GRAPHQL, headers=headers, json={"query": query, "variables": variables or {}})
    assert response.status_code == 200, response.text
    body = response.json()
    assert "errors" not in body, body
    return body["data"]


def eventually(
    fetch: Callable[[], dict], done: Callable[[dict], bool], what: str, timeout: float = 60
) -> dict:
    deadline = time.monotonic() + timeout
    value: dict = {}
    while time.monotonic() < deadline:
        value = fetch()
        if done(value):
            return value
        time.sleep(0.5)
    pytest.fail(f"{what} not reflected within {timeout}s (is progress-worker running?): {value}")


@pytest.fixture
def runner(issue_token: Callable[..., str]) -> tuple[str, dict[str, str]]:
    object_id = str(uuid.uuid4())
    return f"{TEST_TENANT}:{object_id}", {"Authorization": f"Bearer {issue_token(object_id)}"}


def test_graphql_requires_a_token_at_the_gateway(gateway: httpx.Client) -> None:
    assert gateway.post(GRAPHQL, json={"query": "{ syncStatus { state } }"}).status_code == 401


def test_activity_changes_flow_into_weekly_and_monthly_analytics(
    gateway: httpx.Client, runner: tuple[str, dict[str, str]], issue_token: Callable[..., str]
) -> None:
    _, headers = runner
    day = date.today() - timedelta(days=1)
    variables = {"from": (day - timedelta(days=6)).isoformat(), "to": date.today().isoformat()}

    ids = []
    for distance, duration in ((10_000, 3000), (5_000, 1800)):
        created = gateway.post(
            f"{ACTIVITIES}/manual",
            headers=headers,
            json={
                "local_date": day.isoformat(),
                "start_time": "07:00",
                "distance_m": distance,
                "duration_s": duration,
            },
        )
        assert created.status_code == 201, created.text
        ids.append(created.json()["id"])

    def week_of_day(data: dict) -> dict:
        monday = (day - timedelta(days=day.weekday())).isoformat()
        return next(w for w in data["weeklyProgress"] if w["weekStart"] == monday)

    data = eventually(
        lambda: gql(gateway, headers, WEEKS, variables),
        lambda d: week_of_day(d)["runCount"] == 2,
        "two imported runs",
    )
    week = week_of_day(data)
    assert week["distanceM"] == 15_000
    assert week["averagePaceSPerKm"] == pytest.approx(4800 / 15)  # distance-weighted
    assert data["activities"]["total"] == 2
    month = next(m for m in data["monthlyProgress"] if (m["year"], m["month"]) == (day.year, day.month))
    assert month["runCount"] >= 2

    # Edit and delete through the Activity Service: the projection follows.
    patched = gateway.patch(f"{ACTIVITIES}/{ids[0]}", headers=headers, json={"distance_m": 12_000})
    assert patched.status_code == 200, patched.text
    assert gateway.delete(f"{ACTIVITIES}/{ids[1]}", headers=headers).status_code == 204
    data = eventually(
        lambda: gql(gateway, headers, WEEKS, variables),
        lambda d: week_of_day(d)["runCount"] == 1 and week_of_day(d)["distanceM"] == 12_000,
        "edit + delete",
    )

    # Another user sees none of it.
    other = {"Authorization": f"Bearer {issue_token(str(uuid.uuid4()))}"}
    assert gql(gateway, other, WEEKS, variables)["activities"]["total"] == 0


def test_training_plan_events_drive_adherence(
    gateway: httpx.Client, runner: tuple[str, dict[str, str]], kafka_bootstrap: str
) -> None:
    user_key, headers = runner
    assert (
        gateway.put(
            "/api/users/v1/me/preferences",
            headers=headers,
            json={
                "experience_level": "intermediate",
                "training_days": [2, 4, 6, 7],
                "long_run_day": 7,
                "weekly_run_count": 4,
            },
        ).status_code
        == 200
    )
    race_date = date.today() + timedelta(weeks=8, days=3)
    race = gateway.post(
        f"{TRAINING}/races",
        headers=headers,
        json={
            "name": "Progress 10K",
            "distance": "10k",
            "race_date": race_date.isoformat(),
            "target_time_s": 3000,
        },
    )
    assert race.status_code == 201, race.text
    started = gateway.post(f"{TRAINING}/plans/generate", headers=headers, json={"time_zone": "UTC"})
    assert started.status_code == 202, started.text
    job = eventually(
        lambda: gateway.get(f"{TRAINING}/plans/jobs/{started.json()['id']}", headers=headers).json(),
        lambda j: j["status"] in ("completed", "failed"),
        "plan generation",
    )
    assert job["status"] == "completed", job
    accepted = gateway.post(f"{TRAINING}/plans/drafts/{job['draft_id']}/accept", headers=headers, json={})
    assert accepted.status_code == 201, accepted.text
    plan_id = accepted.json()["plan_id"]
    plan = gateway.get(f"{TRAINING}/plans/active", headers=headers).json()
    start = date.fromisoformat(plan["start_date"])
    end = start + timedelta(days=27)
    calendar = gateway.get(
        f"{TRAINING}/plans/{plan_id}/calendar",
        headers=headers,
        params={"from": start.isoformat(), "to": end.isoformat()},
    ).json()
    runs = [w for w in calendar["workouts"] if w["type"] != "rest"]

    query = """
    query($from: Date!, $to: Date!) {
      trainingAdherence(from: $from, to: $to) {
        eligibleWorkouts completedWorkouts upcomingWorkouts adherencePct plannedDistanceM completedDistanceM
      }
      plannedVsActual(from: $from, to: $to) { weekStart plannedWorkouts plannedDistanceM actualDistanceM }
    }"""
    variables = {"from": start.isoformat(), "to": end.isoformat()}
    data = eventually(
        lambda: gql(gateway, headers, query, variables),
        lambda d: d["trainingAdherence"]["upcomingWorkouts"] == len(runs),
        "plan projection",
    )
    # The plan starts tomorrow: nothing is due yet, so adherence is undefined, not 0 % or 100 %.
    assert data["trainingAdherence"]["eligibleWorkouts"] == 0
    assert data["trainingAdherence"]["adherencePct"] is None
    # plannedVsActual covers whole ISO weeks: compare with the calendar of the same weeks.
    weeks_end = end + timedelta(days=6 - end.weekday())
    whole_weeks = gateway.get(
        f"{TRAINING}/plans/{plan_id}/calendar",
        headers=headers,
        params={"from": start.isoformat(), "to": weeks_end.isoformat()},
    ).json()
    planned = sum(w["plannedDistanceM"] for w in data["plannedVsActual"])
    expected = sum(w["distance_m"] or 0 for w in whole_weeks["workouts"] if w["type"] != "rest")
    assert planned == pytest.approx(expected)

    # A run matched to a planned workout (Activity topic -> training-worker match ->
    # workout.activity_matched -> progress-worker) counts as completed.
    workout = next(w for w in runs if w["type"] == "long")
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
                "external_id": f"it-{activity_id[:8]}",
                "activity_type": "running",
                "start_time": f"{workout['date']}T07:00:00+00:00",
                "local_date": workout["date"],
                "utc_offset_minutes": 0,
                "distance_m": workout["distance_m"],
                "moving_duration_s": 3600,
                "elapsed_duration_s": 3650,
                "average_pace_s_per_km": 3600 / (workout["distance_m"] / 1000),
                "average_heart_rate": 145,
            }
        },
    )
    producer = Producer({"bootstrap.servers": kafka_bootstrap})
    for _ in range(2):  # at-least-once: the duplicate must not double count
        producer.produce("runcloud.activities", key=user_key.encode(), value=event.to_json_bytes())
    assert producer.flush(10) == 0
    data = eventually(
        lambda: gql(gateway, headers, query, variables),
        lambda d: d["trainingAdherence"]["completedWorkouts"] == 1,
        "matched workout",
    )
    adherence = data["trainingAdherence"]
    assert adherence["eligibleWorkouts"] == 1 and adherence["adherencePct"] == 100.0
    assert adherence["completedDistanceM"] == pytest.approx(workout["distance_m"])
    assert sum(w["actualDistanceM"] for w in data["plannedVsActual"]) == pytest.approx(workout["distance_m"])


# ------------------------------------------------------------------------------- gRPC
@pytest.fixture(scope="module")
def grpc_stubs(tmp_path_factory: pytest.TempPathFactory):
    grpc = pytest.importorskip("grpc")
    from grpc_tools import protoc

    out = tmp_path_factory.mktemp("proto")
    (out / "runcloud_proto").mkdir()
    (out / "runcloud_proto" / "__init__.py").write_text("")
    result = protoc.main(
        [
            "protoc",
            f"-Iruncloud_proto={PROTO_DIR}",
            # google/protobuf/*.proto (well-known types) ship with grpc_tools.
            f"-I{Path(protoc.__file__).parent / '_proto'}",
            f"--python_out={out}",
            f"--grpc_python_out={out}",
            "runcloud_proto/activity_service.proto",
        ]
    )
    assert result == 0
    sys.path.insert(0, str(out))
    from runcloud_proto import activity_service_pb2 as pb
    from runcloud_proto import activity_service_pb2_grpc as pb_grpc

    channel = grpc.insecure_channel(os.environ.get("ACTIVITY_GRPC_TARGET", "activity-service:50051"))
    yield grpc, pb, pb_grpc.ActivityServiceStub(channel)
    channel.close()


def _service_metadata(token: str | None = None) -> list[tuple[str, str]]:
    return [
        ("x-service-name", "progress-service"),
        ("x-service-token", token or os.environ["PROGRESS_GRPC_TOKEN"]),
        ("x-request-id", f"it-{uuid.uuid4().hex[:8]}"),
    ]


def test_activity_grpc_api(
    grpc_stubs, gateway: httpx.Client, runner: tuple[str, dict[str, str]], issue_token: Callable[..., str]
) -> None:
    grpc, pb, stub = grpc_stubs
    user_key, headers = runner
    days = [date.today() - timedelta(days=n) for n in (1, 2, 40)]
    for n, day in enumerate(days):
        created = gateway.post(
            f"{ACTIVITIES}/manual",
            headers=headers,
            json={"local_date": day.isoformat(), "distance_m": 5000 + n, "duration_s": 1500},
        )
        assert created.status_code == 201, created.text

    def local(d: date):
        return pb.LocalDate(year=d.year, month=d.month, day=d.day)

    recent = (local(date.today() - timedelta(days=7)), local(date.today()))
    backfill = [*_service_metadata(), ("x-purpose", "backfill")]

    # Delegated access: the user's own token for the user's own data.
    delegated = [*_service_metadata(), ("authorization", headers["Authorization"])]
    page = stub.ListActivities(
        pb.ListActivitiesRequest(user_key=user_key, from_date=recent[0], to_date=recent[1], page_size=1),
        metadata=delegated,
        timeout=5,
    )
    assert len(page.activities) == 1 and page.next_page_token
    second = stub.ListActivities(
        pb.ListActivitiesRequest(
            user_key=user_key,
            from_date=recent[0],
            to_date=recent[1],
            page_size=1,
            page_token=page.next_page_token,
        ),
        metadata=delegated,
        timeout=5,
    )
    assert len(second.activities) == 1 and not second.next_page_token  # the 40-day-old run is outside

    summary = stub.GetActivitySummary(
        pb.GetActivitySummaryRequest(user_key=user_key, from_date=local(days[2]), to_date=recent[1]),
        metadata=[*_service_metadata(), ("x-purpose", "verification")],
        timeout=5,
    )
    assert summary.activity_count == 3 and summary.total_distance_m == 15_003

    single = stub.GetActivity(
        pb.GetActivityRequest(user_key=user_key, activity_id=page.activities[0].activity_id),
        metadata=backfill,
        timeout=5,
    )
    assert single.activity_id == page.activities[0].activity_id

    def code(call: Callable[[], object]):
        with pytest.raises(grpc.RpcError) as caught:
            call()
        return caught.value.code()

    request = pb.ListActivitiesRequest(user_key=user_key, from_date=recent[0], to_date=recent[1])
    assert code(lambda: stub.ListActivities(request, timeout=5)) == grpc.StatusCode.UNAUTHENTICATED
    wrong = [*_service_metadata("x" * 40), ("x-purpose", "backfill")]
    assert (
        code(lambda: stub.ListActivities(request, metadata=wrong, timeout=5))
        == grpc.StatusCode.UNAUTHENTICATED
    )
    # A service secret plus a user id alone (no user token, no purpose) is not enough.
    assert code(lambda: stub.ListActivities(request, metadata=_service_metadata(), timeout=5)) == (
        grpc.StatusCode.PERMISSION_DENIED
    )
    # Someone else's token cannot read this user's data.
    foreign = [*_service_metadata(), ("authorization", f"Bearer {issue_token(str(uuid.uuid4()))}")]
    assert (
        code(lambda: stub.ListActivities(request, metadata=foreign, timeout=5))
        == grpc.StatusCode.PERMISSION_DENIED
    )
    reversed_range = pb.ListActivitiesRequest(user_key=user_key, from_date=recent[1], to_date=recent[0])
    assert (
        code(lambda: stub.ListActivities(reversed_range, metadata=backfill, timeout=5))
        == grpc.StatusCode.INVALID_ARGUMENT
    )
    missing = pb.GetActivityRequest(user_key=user_key, activity_id=str(uuid.uuid4()))
    assert code(lambda: stub.GetActivity(missing, metadata=backfill, timeout=5)) == grpc.StatusCode.NOT_FOUND
