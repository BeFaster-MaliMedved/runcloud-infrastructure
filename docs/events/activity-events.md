# Activity events (`runcloud.activities`)

Produced by the Activity Service through a **transactional outbox**, published to Kafka topic
**`runcloud.activities`** (3 partitions). Every message uses the shared
[event envelope v1](../../contracts/README.md) (`runcloud_contracts.EventEnvelope`, JSON Schema
`contracts/src/runcloud_contracts/schemas/event-envelope.v1.json`).

## Message format

| Kafka part | Value |
|---|---|
| Key | `user_key` (`"<tenant id>:<object id>"`): all events of one user are on one partition, **in order** |
| Value | The envelope as JSON (UTF-8) |
| Headers | `event_id`, `event_type`, `schema_version` (for routing without parsing the body) |

Envelope fields as used here:

| Field | Value |
|---|---|
| `envelope_version` | `1` |
| `event_id` | UUID, unique per event: **consumers deduplicate on it** |
| `event_type` | see below |
| `schema_version` | payload version, currently `1` for every type |
| `occurred_at` | UTC timestamp of the change |
| `producer` | `activity-service` |
| `correlation_id` | The request ID (`X-Request-ID`) of the API call that caused it. All events of one sync job share the correlation ID of the request that created the job; scheduled jobs use `scheduled-<uuid>` |
| `causation_id` | `null` |
| `user_id` | the `user_key` |
| `aggregate_id` | activity ID for `activity.*`; sync job ID for `activity.sync.*` (**added to envelope v1 in M3**, optional, backwards compatible) |

## Event types

### `activity.imported` (v1)

A new activity: imported from Garmin or demo, or **created manually** (`source: "manual"`). A
manual entry is a new activity for downstream services just like an import, so it uses the same
type and consumers do not need to handle two.

```json
{
  "envelope_version": 1,
  "event_id": "0b5d7c64-…",
  "event_type": "activity.imported",
  "schema_version": 1,
  "occurred_at": "2026-12-09T10:00:03.123456+00:00",
  "producer": "activity-service",
  "correlation_id": "3f9a…",
  "causation_id": null,
  "user_id": "11111111-2222-3333-4444-555555555555:aaaaaaaa-…",
  "aggregate_id": "4c1f2c1e-…",
  "payload": {
    "activity": {
      "activity_id": "4c1f2c1e-…",
      "source": "garmin",
      "external_id": "12345678901",
      "activity_type": "running",
      "start_time": "2026-12-01T06:30:00+00:00",
      "local_date": "2026-12-01",
      "utc_offset_minutes": 60,
      "distance_m": 10000.0,
      "moving_duration_s": 3000.0,
      "elapsed_duration_s": 3100.0,
      "average_pace_s_per_km": 300.0,
      "average_heart_rate": 150,
      "max_heart_rate": 172,
      "elevation_gain_m": 55.5,
      "calories": 640.0
    }
  }
}
```

Missing metrics are `null`. Names, locations and credentials are **never** included.

### `activity.updated` (v1)

Same payload as `activity.imported`, with the new values. Emitted when a re-synchronized activity
changed in Garmin (only if some normalized field differs) or a manual activity was edited.

### `activity.deleted` (v1)

```json
"payload": { "activity_id": "4c1f2c1e-…", "source": "manual" }
```

Emitted when a manual activity is deleted. Deletions in Garmin are not detected in Milestone 3.

### `activity.sync.completed` (v1)

```json
"aggregate_id": "<job id>",
"payload": {
  "job_id": "9b2e…", "provider": "garmin_personal", "sync_type": "scheduled",
  "range_start": "2026-12-06", "range_end": "2026-12-10",
  "fetched": 5, "imported": 1, "updated": 0, "skipped": 4
}
```

Written after the job's activity events, so in normal operation it arrives after them (see
ordering below); a consumer can treat it as "this user's activities are up to date".

### `activity.sync.failed` (v1)

Same fields plus `error_code` and `error_summary` (a user-safe message):

| `error_code` | Meaning |
|---|---|
| `invalid_credentials` | Key rejected or expired: the user must reconnect |
| `rate_limited`, `provider_unavailable` | Gave up after `SYNC_MAX_RETRIES` |
| `provider_response_error` | Unexpected response from Garmin |
| `credentials_unreadable` | Stored credentials cannot be decrypted (key rotation problem) |
| `disconnected`, `disabled`, `interrupted`, `internal_error` | Job could not run or finish |

Retries in between are not published; only the final outcome is.

## Delivery guarantees

- **Atomic with the data:** an event is written in the same transaction as the change.
- **At least once:** the worker marks an event published only after `acks=all` from Kafka. A
  crash between the ack and the commit re-sends it, so consumers must be idempotent (`event_id`).
- **Ordered per user in normal operation:** one partition per user and the outbox is published
  in creation order. If one publish fails and is retried, later events of that user may arrive
  before it, so consumers must not rely on strict order (use `occurred_at` and the payload,
  e.g. apply `activity.updated` only if newer). No ordering across users.
- Publish failures are retried with exponential backoff (up to 5 min apart); rows stay `pending`
  in `outbox_events` meanwhile.

## Versioning

Additive payload changes (new optional fields) keep `schema_version` 1. Removing, renaming or
changing the meaning of a field means a new `schema_version`, which consumers check. Envelope
changes follow the contracts package rules.
