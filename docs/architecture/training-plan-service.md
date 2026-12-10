# Training Plan Service architecture (Milestone 4)

Repository: `runcloud-training-service` · database: `training_db` (role `training_app`) ·
gateway prefix: `/api/training` · Kafka: produces `runcloud.training-plans` and
`runcloud.workouts`, consumes `runcloud.activities`.

Related: [event sourcing and CQRS](event-sourcing-cqrs.md) · [API](../api/training-plan-service.md) ·
[events](../events/training-plan-events.md) · [LLM provider](../integrations/llm-provider.md) ·
[plan generation (development)](../development/plan-generation.md)

## Components

```mermaid
flowchart LR
    fe["Frontend"] -->|"HTTPS + bearer token"| kong["Kong /api/training"]
    kong --> api["training-service (FastAPI)"]
    api -->|"token relay: caller's token"| us["user-service<br/>preferences, unavailability"]
    api -->|"token relay"| as["activity-service<br/>recent activities"]
    api --> db[("training_db")]
    worker["training-worker<br/>(same image)"] --> db
    worker -->|"generation"| llm["LLM provider<br/>mock or OpenAI-compatible"]
    worker -->|"outbox publisher"| k1{{"runcloud.training-plans<br/>runcloud.workouts"}}
    k2{{"runcloud.activities"}} -->|"consumer group training-service"| worker
```

| Component | Responsibility |
|---|---|
| **API** (`app/api`) | Race goals, generation requests, draft preview/accept, plan queries (projections), commands on plans (edit, reschedule, add, remove, complete, restore), match decisions. Every request is authenticated with the shared `runcloud_auth` package; the user is `tid:oid` from the verified token. |
| **Worker** (`app/worker.py`) | One loop: recover expired job leases → claim and run generation jobs (thread pool, `LLM_MAX_CONCURRENT`) → consume activity events → publish the outbox. Heartbeat file for the container health check. |
| **Domain** (`app/domain`) | Pure, framework-free: plan model, context building, validation rules, LLM proposal contract, event application/replay, schedule diff. |
| **Providers** (`app/providers`) | `MockProvider` (deterministic rule-based planner, default) and `OpenAICompatibleProvider` (HTTP, structured output). Selected by `LLM_PROVIDER`. |
| **Event store and projections** (`app/services/eventstore.py`, `projections.py`) | Append-only `plan_events`; projections updated in the same transaction; rebuild from events. |
| **CLI** (`app/cli.py`) | `rebuild-projections [--plan-id]`, `verify-projections`. |

## Data model (`training_db`)

| Table | Kind | Notes |
|---|---|---|
| `race_goals` | state | One `active` goal per user (partial unique index). Changing it marks older drafts stale (`updated_at` check). |
| `generation_jobs` | state | Status, attempts, lease (`locked_until`, `lease_token`), input snapshot (race, preferences, unavailability, history summary), attempt log (provider, model, duration, token usage, validation codes — **never prompts**), `Idempotency-Key`. Partial unique index: one active job per user. |
| `plan_drafts` | state | Validated plan content awaiting a decision: `pending` → `accepted` / `discarded`; expires after `DRAFT_MAX_AGE_HOURS`. |
| `plan_events` | **event store** | Append-only (trigger rejects `UPDATE`/`DELETE`), unique `(aggregate_id, aggregate_version)`. |
| `plan_view`, `workout_view`, `plan_version_view` | projections | Read model for every query; rebuildable. |
| `outbox_events` | outbox | One row per domain event with its topic and key (`user_key`). |
| `activity_facts` | consumer state | Latest known facts of each activity (date, distance, duration, deleted), from Kafka. |
| `activity_matches`, `match_decisions` | consumer state | Current matching state per activity (unique matched workout) and the full decision log. |
| `processed_messages`, `failed_messages` | consumer state | Idempotency by event id; messages that could not be processed (with error). |

## Decisions

| Decision | Choice | Why |
|---|---|---|
| Where the context comes from | **Synchronous REST calls with token relay** when the user requests generation: `GET /v1/me/preferences`, `GET /v1/me/unavailability` (User Service) and `GET /v1/activities` for the last `HISTORY_DAYS` days (Activity Service), forwarding the caller's own bearer token over the internal network. The result is stored as the job's input snapshot. | No new internal endpoints or shared secrets; each service keeps enforcing its own authorization on its own data. The snapshot makes a job reproducible and independent of later changes. Failures map to `503 dependency_unavailable` / `502 dependency_error` (`401`/`403 dependency_auth` if the token is refused) before any job is created. |
| Plan generation | **Asynchronous job** + worker; the API returns `202` with the job. | LLM calls take tens of seconds; the request must not hold a connection or a database transaction. Leases make a crashed worker's job recoverable. |
| Acceptance | **Explicit**: a generated plan is a draft until the user accepts it; accepting while another plan is active needs `replace_active_plan: true`. | The user stays in control; no silent replacement. |
| Plan persistence | **Event sourcing** for plans (one aggregate per plan), **CQRS** projections updated **synchronously in the same transaction**. | Full, immutable history (versions, compare, restore) and a read model that is never behind the commands. See [event-sourcing-cqrs.md](event-sourcing-cqrs.md). |
| Concurrency | Optimistic: every command carries `expected_version`; the store has unique `(plan, version)`. | Two tabs or a synced activity never overwrite each other silently (`409 version_conflict`). |
| Activity matching | Deterministic rules in the consumer; ambiguous cases become **suggestions** the user decides. | Predictable and explainable; no hidden heuristics. |
| Gateway paths | Service paths are `/v1/...`, so the public paths are `/api/training/v1/...` (same documented deviation as the Activity Service). | Consistent versioning across services. |

## Generation flow

1. `POST /v1/plans/generate` → checks (active race goal, one active job, daily limit, minimum
   interval, `Idempotency-Key`), collects the context (token relay), builds it
   ([context checks](../development/plan-generation.md#context)) and refuses blocking problems
   with `422 context_invalid` — no job is created for an impossible request.
2. The job is `queued`. A worker claims it (`FOR UPDATE SKIP LOCKED`, advisory lock limiting
   global concurrency, lease token), status `running`.
3. The provider returns JSON. It is parsed against the strict schema, converted (km → m,
   minutes → s, stable workout ids derived from the job id) and validated (`validating`).
4. Invalid output → a **repair** request: the original prompt plus the validator's messages
   (not the rejected answer, which would double the request size), at most
   `GENERATION_REPAIR_ATTEMPTS` times; then the job fails with `plan_invalid`.
   Transient provider errors (timeouts, 429, 5xx) → `retry_pending` with exponential backoff
   (`Retry-After` respected), at most `GENERATION_MAX_ATTEMPTS`. Configuration errors
   (401/403/404 model), requests over the provider's per-request token limit (413) and cut-off
   answers fail immediately with an explanation.
5. Valid → a `plan_drafts` row, job `completed`. Every write checks the lease token, so a worker
   whose lease was taken over writes nothing.
6. The user previews and accepts the draft: under a per-user advisory lock, the draft is
   re-validated, `plan.created` (v1) and `plan.activated` (v2) are appended, the previous plan
   (if replaced) gets `plan.archived`, and activities already done in the plan period are matched.

## Activity matching

| Situation | Outcome |
|---|---|
| A planned run on the same date and the distance is 0.5–1.6 × planned (or no planned distance) | **matched** automatically → `workout.activity_matched` (the workout is completed) |
| Same date but distance outside that range, several runs that day, or a run on the day before/after | **suggested** (reason `distance_mismatch` / `multiple_candidates` / `adjacent_day`) — the user confirms or rejects |
| No active plan, outside the plan period, or no workout nearby | **unmatched** (recorded only) |
| The user rejects a match | **dismissed** — final, later updates of that activity do not re-match it |
| `activity.updated` with a new date | Old match released (`workout.activity_unmatched`), matched again |
| `activity.deleted` | Match released |
| An event older than the known state, or an activity id owned by another user | Ignored (`stale`) / recorded as failed (`invalid`) |

## Security

- Identity only from the verified token (`tid:oid`); every query filters by it; other users'
  resources return `404`.
- LLM credentials only in the environment (`LLM_API_KEY`, `SecretStr`, never logged); HTTPS
  required outside tests. Routine tests and CI use the mock provider: no paid calls.
- Prompts contain the training context only (no names, e-mail, ids or tokens); they are not
  stored, logged or published. Model text is sanitized (control characters removed, length
  limited) and rendered as plain text by the frontend (React escaping).
- Kafka payloads contain plan data, never prompts or credentials.
- Rate limits: one active job per user, `GENERATION_DAILY_LIMIT`, `GENERATION_MIN_INTERVAL_SECONDS`.

## Deliberate limits (Milestone 4)

- No AI coach chat and no automatic plan adaptation from training results (later milestones).
- No notifications; the frontend polls the job.
- Unavailability added **after** acceptance does not change the plan automatically: edits show
  warnings and the user reschedules.
- The training-plan topics have no consumers yet (Progress/Coach services come later).
