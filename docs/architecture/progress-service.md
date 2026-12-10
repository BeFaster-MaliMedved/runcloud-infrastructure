# Progress Service

The Progress Service (`runcloud-progress-service`, gateway prefix `/api/progress`) turns runs and
training plans into analytics: weekly and monthly volume, pace trends, running frequency,
training adherence and planned-versus-actual comparisons. It is a **read model**: it owns no
source data, only projections it can always rebuild.

## Responsibilities and boundaries

| The Progress Service does | It never does |
|---|---|
| Consume `runcloud.activities`, `runcloud.training-plans`, `runcloud.workouts` | Connect to `activity_db` or `training_db` (its role cannot: database-per-service) |
| Keep projections and aggregates in its own `progress_db` | Change activities, plans or workouts (the GraphQL API has no mutations) |
| Serve analytics through GraphQL (`POST /graphql`), always for the token's own user | Accept a user id from the client |
| Rebuild projections from the source services' APIs (Activity Service **gRPC**, Training Plan Service internal snapshot endpoint) | Expose rebuilds over HTTP (operators run a CLI in the container) |
| Report how fresh its analytics are | Show raw Kafka payloads or dead letters to users |

```mermaid
flowchart LR
    fe["Frontend /progress"] -->|"POST /api/progress/graphql (Bearer)"| kong["Kong"] --> api["progress-service (API)"]
    api --> pdb[(progress_db)]
    as["activity-service"] -->|"activity.imported / updated / deleted"| kafka{{Kafka}}
    ts["training-service"] -->|"plan.* / workout.*"| kafka
    kafka -->|"consumer group progress-service"| worker["progress-worker"] --> pdb
    cli["python -m app.cli rebuild / verify"] -->|"gRPC ListActivities, GetActivitySummary<br/>(x-service-token, x-purpose)"| as
    cli -->|"GET /internal/v1/progress/plans<br/>(X-Internal-Token)"| ts
    cli --> pdb
```

Two containers run the same image:

| Container | Command | Role |
|---|---|---|
| `progress-service` | `uvicorn app.main:create_app` | GraphQL + health; applies migrations (`RUN_MIGRATIONS=true`) |
| `progress-worker` | `python -m app.worker` | Kafka consumer; healthcheck `python -m app.worker --healthcheck` (heartbeat file, 60 s) |

## Data ownership

`progress_db` contains only data derived from events or snapshots. Every table can be emptied and
rebuilt ([analytics rebuild](../development/analytics-rebuild.md)); nothing in it is the system
of record. Tables and formulas: [analytics projections](analytics-projections.md).

## Authentication and isolation

- GraphQL: the Entra access token is validated **before** GraphQL executes (FastAPI dependency on
  the router: 401/403 otherwise, `WWW-Authenticate` challenge). The user is the token's
  `tid:oid`; no query takes a user argument, so another user's data cannot be requested.
- Every SQL statement filters by that user key; projections from an event of user A can never
  modify a row of user B (the projector rejects such an event as invalid).
- gRPC to the Activity Service: per-caller secret plus an explicit `read_any_user` grant used only
  with a declared purpose (backfill / reconciliation / verification), see
  [Activity gRPC API](../api/activity-grpc.md).
- Training snapshots: `X-Internal-Token` (`INTERNAL_PROGRESS_TOKEN`), a secret only the
  Progress Service holds; Kong answers 404 for every `/api/*/internal` path.

## Eventual consistency and freshness

A run is visible in analytics after: Activity Service commit → outbox → Kafka → progress-worker
transaction. Normally this is a few seconds. The `syncStatus` query (and the banner on the
Progress page) reports:

| State | Meaning |
|---|---|
| `synchronized` | Consumer lag 0, worker alive, nothing waiting |
| `catching_up` | Messages not yet consumed, or plan events waiting for an earlier version |
| `incomplete` | An event of this user was dead-lettered (since the last rebuild), or a plan event waited longer than `PARKED_EVENT_ALERT_SECONDS` |
| `stalled` | No worker heartbeat for `WORKER_STALE_SECONDS` |
| `unknown` | The worker has not recorded any consumer position yet |

Lag is recorded per partition in `consumer_offsets` (committed offset, high watermark) every
`LAG_REFRESH_SECONDS` and as soon as the consumer is idle.

## Failure handling

| Failure | Behaviour |
|---|---|
| Duplicate delivery | `processed_events` claim in the same transaction: applied once |
| Plan events out of order (two topics) | Applied strictly in `plan_version` order; early ones parked, drained when the gap is filled |
| Invalid / unsupported event | Dead-lettered (`dead_letter_events`), offset committed, worker continues |
| Database error | Retried with backoff up to `CONSUMER_MAX_ATTEMPTS`, then dead-lettered |
| Database down (cannot even dead-letter) | Nothing committed; seek back; delivered again later |
| Worker crash | Resumes from the last committed offsets (committed once per batch, after the DB commit); re-delivered messages are deduplicated |
| Activity Service unreachable during a rebuild | gRPC deadline + bounded retries; the user is recorded as failed, the run continues |
| Lost or corrupted projections | `python -m app.cli rebuild --all` from the source services |

## Performance notes

- Indexes: `(user_key, local_date)` on activities, `(user_key, scheduled_date)` on workouts;
  weekly/monthly aggregates keyed by user and period.
- An event recomputes only the weeks and months it touched (a handful of indexed aggregate
  queries); GraphQL fields run a fixed number of queries each (no per-row resolvers).
- Adherence and planned-versus-actual are computed at query time over at most
  `GRAPHQL_MAX_RANGE_DAYS` (731) of one user's workouts, because "due" depends on today.
- Expected limits: comfortably thousands of runs per user and tens of thousands of users on one
  PostgreSQL instance. Beyond that, partition the worker by Kafka partition (more replicas in the
  same consumer group) and precompute adherence per day.

## Configuration

See `runcloud-progress-service/.env.example`. Compose provides `KAFKA_BOOTSTRAP_SERVERS`,
`ACTIVITY_GRPC_TARGET`, `GRPC_SERVICE_TOKEN` (= `PROGRESS_GRPC_TOKEN` in `.env`),
`TRAINING_SERVICE_URL` and `INTERNAL_PROGRESS_TOKEN` (= `PROGRESS_INTERNAL_TOKEN`).
