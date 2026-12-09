"""Common envelope wrapping every RunCloud Kafka event.

Wire format: UTF-8 JSON, validated by schemas/event-envelope.v1.json. ``envelope_version`` versions
the envelope itself; ``schema_version`` versions the payload of each individual ``event_type``.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from importlib import resources
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

ENVELOPE_SCHEMA_VERSION = 1


def _utc_now() -> datetime:
    return datetime.now(UTC)


class EventEnvelope(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    envelope_version: Literal[1] = ENVELOPE_SCHEMA_VERSION
    event_id: UUID = Field(default_factory=uuid4, description="Unique ID; consumers deduplicate on it.")
    event_type: str = Field(
        pattern=r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$",
        max_length=100,
        description="Dotted name, e.g. 'activity.imported'.",
    )
    schema_version: int = Field(ge=1, description="Version of the payload schema for event_type.")
    occurred_at: AwareDatetime = Field(default_factory=_utc_now, description="When it happened (UTC).")
    producer: str = Field(
        min_length=1, max_length=64, description="Producing service, e.g. 'activity-service'."
    )
    correlation_id: str = Field(
        min_length=1,
        max_length=128,
        description="Request ID of the originating request (X-Request-ID), propagated end to end.",
    )
    causation_id: UUID | None = Field(default=None, description="event_id of the event that caused this one.")
    user_id: str | None = Field(default=None, max_length=128, description="Stable external user identifier.")
    aggregate_id: str | None = Field(
        default=None,
        max_length=128,
        description="ID of the entity the event is about (e.g. the activity ID); also the ordering key.",
    )
    payload: dict[str, Any] = Field(default_factory=dict)

    def to_json_bytes(self) -> bytes:
        return self.model_dump_json().encode("utf-8")

    @classmethod
    def from_json_bytes(cls, data: bytes | str) -> EventEnvelope:
        return cls.model_validate_json(data)


def load_envelope_schema() -> dict[str, Any]:
    """The language-neutral JSON Schema for the envelope (for non-Python consumers and tests)."""
    text = resources.files("runcloud_contracts").joinpath("schemas/event-envelope.v1.json").read_text()
    return json.loads(text)
