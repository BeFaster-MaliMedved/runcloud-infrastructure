# Activity Service architecture (Milestone 3)

The Activity Service owns everything about a runner's completed runs: the data-source connection
(Garmin Personal API or demo), synchronization, normalization and deduplication, manual entries,
and the `activity.*` events other services consume. It owns `activity_db`; nothing else reads it.

## Components

```mermaid
flowchart LR
    Browser["Browser (React SPA)"] -->|"HTTPS + Entra token<br/>/api/activities/v1/..."| Kong
    Kong -->|"strips /api/activities"| API["activity-service<br/>(FastAPI)"]
    Timer["Scheduler<br/>(local: make trigger-sync<br/>Azure: Function timer, M8)"] -->|"POST /internal/v1/sync/scheduled<br/>X-Internal-Token"| API
    API -->|"connections, jobs,<br/>activities, outbox"| DB[("activity_db<br/>PostgreSQL")]
    Worker["activity-worker<br/>(python -m app.worker)"] -->|"claim jobs (SKIP LOCKED),<br/>upsert activities + outbox"| DB
    Worker -->|"Personal API<br/>(HTTPS, Bearer token)"| Garmin["Garmin Connect<br/>Personal API"]
    Worker -->|"publish outbox<br/>acks=all, idempotent"| Kafka[["Kafka<br/>runcloud.activities"]]
    Kafka -.->|"consumers (later milestones)"| Others["training / progress / coach"]
```

| Component | Responsibility |
|---|---|
| **API** (`app/main.py`, `app/api/routes/`) | Authenticated REST API; validates Garmin keys on connect (one attempt, ≤ 15 s, within Kong's 30 s upstream timeout; transient failure → 503 *try again*); queues jobs; manual activities. It never runs a sync itself, so requests stay fast |
| **Worker** (`app/worker.py`) | Runs sync jobs (thread pool, `SYNC_CONCURRENCY`), recovers jobs from crashed workers, publishes the outbox to Kafka. Same image, separate container; several replicas are safe |
| **Providers** (`app/providers/`) | `ActivityProvider` interface; `GarminPersonalApiProvider` (official API) and `DemoGarminProvider` (mock). Both return Garmin `SummarizedActivityDTO`-shaped data |
| **Normalization** (`app/domain/normalization.py`) | Provider data → `NormalizedActivity` (SI units, UTC + local time) or `Skipped(reason)` |
| **Services** (`app/services/`) | Connections, sync engine, activities (upsert/dedup), outbox writer |
| **Crypto** (`app/core/crypto.py`) | Fernet/MultiFernet encryption of stored credentials (key rotation) |

## Data model (`activity_db`)

```mermaid
erDiagram
    garmin_connections ||--o{ sync_jobs : "connection_id (SET NULL)"
    garmin_connections {
        uuid id PK
        string user_key UK "tid:oid"
        string provider "garmin_personal | demo"
        bytes encrypted_credentials "Fernet"
        string status "connected | error | reauthorization_required"
        timestamptz last_successful_sync_at
        timestamptz last_sync_attempt_at
        string last_error
    }
    sync_jobs {
        uuid id PK
        string user_key
        string sync_type "initial | manual | scheduled"
        string status "queued | running | retry_pending | completed | failed"
        date range_start
        date range_end
        int fetched_imported_updated_skipped_deleted
        int retry_count
        timestamptz next_attempt_at
        timestamptz locked_until "lease"
        uuid lease_token "new per claim"
        string correlation_id
    }
    running_activities {
        uuid id PK
        string user_key
        string source "garmin | demo | manual"
        string external_id "null for manual"
        timestamptz start_time "UTC"
        timestamp local_start_time
        date local_date
        int utc_offset_minutes
        float distance_m
        float moving_duration_s
        float elapsed_duration_s
        float average_pace_s_per_km
    }
    outbox_events {
        uuid id PK "= event_id"
        bigint sequence "publish order"
        string event_type
        string aggregate_id
        string user_key
        jsonb envelope
        string status "pending | published"
        int attempts
        timestamptz next_attempt_at
    }
```

Key constraints (all enforced by PostgreSQL, migrations `0002`, `0003`):

- `garmin_connections.user_key` is **unique**: one data source per user.
- `running_activities`: unique `(user_key, source, external_id) WHERE external_id IS NOT NULL`.
  This is the **deduplication key**. `source = 'manual'` ⇔ `external_id IS NULL`. Check
  constraints bound distance (≤ 1000 km), durations (≤ 7 days), heart rate (25–250) and offset.
- `sync_jobs`: unique `(connection_id) WHERE status IN ('queued','running','retry_pending')`, so
  there is **at most one active job per connection**, even under concurrent requests.
- Activities are **not** deleted when a connection is removed (the history stays).

## Synchronization

```mermaid
stateDiagram-v2
    [*] --> queued: connect (initial) / Sync now (manual) / timer (scheduled)
    queued --> running: worker claims (FOR UPDATE SKIP LOCKED, lease)
    running --> completed: all pages stored
    running --> retry_pending: timeout / 5xx / 429 / unexpected error
    retry_pending --> running: after backoff (30 s · 2^n, or Retry-After)
    running --> retry_pending: lease expired (worker crashed)
    running --> failed: invalid/expired credentials (no retry)
    retry_pending --> failed: max retries (SYNC_MAX_RETRIES)
    completed --> [*]
    failed --> [*]
```

1. **Request.** `POST /v1/connection` queues an *initial* job; `POST /v1/sync` a *manual* job (at
   most one per `MANUAL_SYNC_MIN_INTERVAL_SECONDS`, else 429); the internal trigger queues
   *scheduled* jobs for every healthy connection. If a job is already active it is returned
   instead (`created: false`).
2. **Range.** Initial: the last `SYNC_INITIAL_DAYS` (30). Incremental: from the last successful
   sync minus `SYNC_OVERLAP_DAYS` (3), so late uploads and edits are caught, capped at
   `SYNC_MAX_RANGE_DAYS` (90). The end is tomorrow (local dates east of UTC).
3. **Fetch.** The provider pages through the range. The Garmin adapter retries timeouts, 5xx
   and 429 itself (bounded, `Retry-After` honoured) before reporting a transient error.
4. **Store.** Per batch of 50, in one transaction: normalize, upsert, write outbox events, update
   the job's counts, and extend the lease. During slow fetches the lease is also renewed every
   `SYNC_LEASE_SECONDS / 3`.
5. **Reconcile deletions.** Only after a *complete* fetch (every page; the Garmin adapter fails
   rather than return a truncated result): stored activities of that source whose local date is
   in the range but which the source no longer returned are deleted, with `activity.deleted`
   (`reason: removed_at_source`). This covers runs deleted in Garmin and runs changed to another
   sport. Guard: if the source returned nothing at all, nothing is deleted. Manual activities and
   other sources are never touched.
6. **Finish.** `completed` + `activity.sync.completed`, or `failed` + `activity.sync.failed`.
   Invalid credentials set the connection to `reauthorization_required`; later syncs are refused
   (409) until the user reconnects.

**Crash safety and ownership.** Jobs are rows in PostgreSQL, so a restart loses nothing. Each
claim gives the job a new `lease_token`. **Every write transaction of a running job first locks
the job row and checks that the token is still its own and the status still `running`** (and
extends the lease). A worker that dies leaves its job `running` with an expired `locked_until`;
recovery clears the token and moves the job to `retry_pending`. If the "dead" worker was only
slow, its next write finds a foreign or no token and stops without writing (`lost`). The same
check stops a running sync when the user disconnects. Because the upsert is idempotent,
re-running a partly finished job is harmless.

## Normalization and deduplication

| Rule | Why |
|---|---|
| Keep only `running` and its subtypes (from Garmin's activity-type tree; demo: fixed list) | RunCloud is a running coach |
| `start_time` = `startTimeGMT` (UTC); `local_start_time`/`local_date` = `startTimeLocal`; offset = local − UTC | A 23:30 run in New York belongs to that local day, not the next UTC day |
| `elapsed` = `elapsedDuration`, else `duration` | Garmin documents both; elapsed is required |
| `moving` dropped if > elapsed | Inconsistent data is discarded, not repaired |
| Pace = moving (else elapsed) time / km; skipped if faster than 2:00 /km | Implausible data is reported as skipped |
| Missing HR, elevation, calories stay missing; HR outside 25–250 dropped | Nothing is estimated or invented |
| Skip: no ID, no/invalid start, zero or missing distance, missing duration, start > 2 days ahead | Counted as `skipped` in the job |
| The raw provider payload is **not stored** | Data minimization |

The **upsert** is `INSERT … ON CONFLICT (user_key, source, external_id) DO UPDATE … WHERE <any
field differs> RETURNING (xmax = 0)`. One statement tells *inserted* (→ `activity.imported`),
*updated* (→ `activity.updated`) and *unchanged* (no write, no event) apart, and it is safe
under concurrency (tested with parallel imports of the same activity).

## Events: transactional outbox

Events are written to `outbox_events` **in the same transaction** as the change, so an event
exists exactly when the change committed. The worker publishes pending rows to Kafka
(`acks=all`, idempotent producer, key = `user_key` so one user's events share a partition) and marks
them `published` only after the broker acknowledges. Failures are retried with backoff. Delivery
is **at least once**: consumers deduplicate on `event_id`. Rows are published in insertion order
(`sequence`). While one of a user's events waits for a retry, that user's later events are held
back, and a PostgreSQL advisory lock allows only one publisher at a time (safe with several worker
replicas). Formats:
[activity events](../events/activity-events.md).

## Security

- Every public endpoint requires an Entra access token (Milestone 2). The user comes **only** from
  the verified token (`tid:oid`), and every query is filtered by it. Another user's activity or
  job is indistinguishable from a missing one (404).
- Garmin keys: validated before storing; Fernet-encrypted at rest with keys from the environment
  (Key Vault in Azure); never returned, logged, or included in errors or events. Access tokens
  live in worker memory only (≤ 24 h).
- The Garmin base URL is trusted configuration, restricted to `https://*.garmin.com|cn` unless
  `APP_ENV=test` (no SSRF through user input). Provider error bodies are never echoed.
- `/internal/...` needs `X-Internal-Token` (constant-time comparison) and is answered 404 by Kong.
- Request bodies reject unknown fields; list ranges and page sizes are bounded; manual syncs are
  rate limited per connection on top of Kong's per-IP limit.
- Events carry metrics only: no activity names, locations or credentials.

## Deliberate limits (Milestone 3)

- Polling only: the Personal API has no webhooks. Scheduled syncs are triggered externally
  (`make trigger-sync` locally; an Azure Function timer in Milestone 8).
- No GPS tracks, laps or FIT files.
- Deletions are detected only inside the ranges that are synchronized (initial window, then
  last success minus the overlap): a run deleted in Garmin months later is not noticed.
- The gRPC contract (`contracts/proto/runcloud/activity/v1`) is defined, but the server comes in a
  later milestone.
