from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import pytest
from jsonschema import Draft202012Validator, FormatChecker
from pydantic import ValidationError
from runcloud_contracts import EventEnvelope, Topic, load_envelope_schema

TOPICS_FILE = Path(__file__).resolve().parents[2] / "kafka" / "topics.txt"


@pytest.fixture(scope="module")
def validator() -> Draft202012Validator:
    schema = load_envelope_schema()
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FormatChecker())


def make_event(**overrides: object) -> EventEnvelope:
    values: dict[str, object] = {
        "event_type": "test.message_published",
        "schema_version": 1,
        "producer": "contracts-tests",
        "correlation_id": "req-123",
        "payload": {"value": 42},
    }
    values.update(overrides)
    return EventEnvelope(**values)  # type: ignore[arg-type]


def test_defaults_generate_id_and_utc_timestamp() -> None:
    event = make_event()

    assert event.event_id.version == 4
    assert event.occurred_at.utcoffset() is not None
    assert event.occurred_at.utcoffset().total_seconds() == 0  # type: ignore[union-attr]
    assert event.envelope_version == 1


def test_json_round_trip() -> None:
    event = make_event(user_id="user-1", causation_id=uuid4())

    assert EventEnvelope.from_json_bytes(event.to_json_bytes()) == event


def test_serialized_event_matches_json_schema(validator: Draft202012Validator) -> None:
    document = json.loads(make_event(user_id="user-1").to_json_bytes())

    validator.validate(document)


@pytest.mark.parametrize(
    "overrides",
    [
        {"event_type": "NoDots"},
        {"event_type": "Activity.Imported"},
        {"schema_version": 0},
        {"correlation_id": ""},
        {"occurred_at": datetime(2026, 1, 1, 12, 0)},  # naive timestamp
        {"unexpected": "field"},
    ],
)
def test_invalid_envelopes_are_rejected(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        make_event(**overrides)


def test_schema_rejects_what_the_model_rejects(validator: Draft202012Validator) -> None:
    document = json.loads(make_event().to_json_bytes())

    for broken in (
        {**document, "event_type": "NoDots"},
        {**document, "schema_version": 0},
        {**document, "extra": True},
        {key: value for key, value in document.items() if key != "correlation_id"},
    ):
        assert not validator.is_valid(broken)


def test_topic_names_match_kafka_topic_file() -> None:
    configured = {
        line.split()[0]
        for line in TOPICS_FILE.read_text().splitlines()
        if line.strip() and not line.startswith("#")
    }

    assert configured == {topic.value for topic in Topic}
