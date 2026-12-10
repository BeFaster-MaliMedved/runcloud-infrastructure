# runcloud-contracts

Shared **messaging contracts** for RunCloud services:

| Module | Contents |
|---|---|
| `envelope.py` | `EventEnvelope`: event ID, event type, payload schema version, UTC timestamp, producer, correlation ID, causation ID, user ID, aggregate ID (optional, added in M3), payload |
| `schemas/event-envelope.v1.json` | The same envelope as a language-neutral JSON Schema (draft 2020-12) |
| `topics.py` | Kafka topic names (`runcloud.activities`, `runcloud.training-plans`, `runcloud.workouts`, `runcloud.sync`) |
| `headers.py` | Shared HTTP header names (`X-Request-ID`) |
| `../proto/runcloud/activity/v1/activity_service.proto` | gRPC contract Progress → Activity Service (served since Milestone 6; generated into both services by `make sync-proto`, checked in CI; [API](../docs/api/activity-grpc.md)) |

**Not here, by design:** database models or repositories. Each service owns its persistence.

## Versioning

- `envelope_version` changes only for breaking envelope changes (a new `event-envelope.vN.json`).
- `schema_version` versions each event type's payload; consumers must accept the versions they
  know and ignore or dead-letter the rest.
- The package is released by tagging this repository (`contracts-vX.Y.Z`). Services pin a tag, so
  a contract change never reaches a service until it upgrades deliberately.

## Use from a service (from Milestone 3)

```bash
uv add "runcloud-contracts @ git+https://github.com/BeFaster-MaliMedved/runcloud-infrastructure@contracts-v0.1.0#subdirectory=contracts"
```

```python
from runcloud_contracts import EventEnvelope, Topic

event = EventEnvelope(
    event_type="activity.imported",
    schema_version=1,
    producer="activity-service",
    correlation_id=request_id,
    user_id=user_id,
    payload={"activity_id": "..."},
)
producer.produce(Topic.ACTIVITIES, key=user_id, value=event.to_json_bytes())
```

## Tests

```bash
uv run pytest contracts/tests     # from the runcloud-infrastructure root
```

## Event catalogues

- [Activity events](../docs/events/activity-events.md) (`runcloud.activities`, Milestone 3)
- [Training plan events](../docs/events/training-plan-events.md) (`runcloud.training-plans`, `runcloud.workouts`, Milestone 4)

`aggregate_id` was added to envelope v1 as an **optional** field (backwards compatible: old
messages without it still validate). It identifies the entity the event is about (e.g. the
activity ID).
