# Event sourcing and CQRS in the Training Plan Service

A training plan is an **event-sourced aggregate**: its state is the result of applying its events
in order. Queries never read events; they read **projections** (CQRS).

```mermaid
flowchart LR
    cmd["Command<br/>(edit, add, remove, complete, restore, accept)"] --> load["Load events<br/>replay → PlanState"]
    load --> check["Check expected_version<br/>validate the result"]
    check --> append["Append event(s)<br/>plan_events"]
    append --> proj["Update projections<br/>plan_view · workout_view · plan_version_view"]
    append --> outbox["outbox_events"]
    proj --> commit[("one transaction")]
    outbox --> commit
    commit -.-> pub["worker publishes outbox → Kafka"]
    q["Queries (calendar, plan, versions)"] --> proj
```

## Event store

`plan_events`: `event_id`, `aggregate_id` (plan id), `aggregate_type` (`training_plan`),
`aggregate_version` (1, 2, 3, …), `event_type`, `schema_version`, `user_key`, `occurred_at`,
`correlation_id`, `causation_id`, `payload` (JSONB).

| Guarantee | How |
|---|---|
| Append-only | A PostgreSQL trigger (`reject_plan_event_changes`) raises on `UPDATE` and `DELETE`. Tested in the service and through the deployed stack. (The table owner could still drop the trigger or `TRUNCATE`; this protects against application bugs and accidental writes, not against a database administrator.) |
| One event per version, no gaps | `aggregate_version = expected_version + n`; unique index on `(aggregate_id, aggregate_version)`. |
| Optimistic concurrency | Three layers: the command checks `expected_version` from the client (`409 version_conflict` with `current_version`); `append` checks it against the replayed state; the unique index rejects a concurrent writer that read the same version (mapped to the same 409). Each layer has its own test. |
| Valid events only | Each event type has a versioned Pydantic payload (`extra="forbid"`). `apply` rejects unknown types or schema versions, wrong ordering, events for workouts not in the plan, events of another user, and activating a plan that is not a fresh draft (`InvalidEvent`). |
| Deterministic replay | `apply` is a pure function of (state, event); `replay(events)` folds them. No clock, randomness or I/O. |

Event types and payloads: [training-plan-events.md](../events/training-plan-events.md).

Plan creation is two events: `plan.created` (v1, the accepted content) and `plan.activated`
(v2). Replacing a plan appends `plan.archived` to the old stream in the same transaction.

## Projections (read model)

| Projection | Content |
|---|---|
| `plan_view` | One row per plan: status, version, race snapshot, dates, summary, week list, generated-by, counts, planned distance. Partial unique index: one active plan per user. |
| `workout_view` | One row per workout of every plan: date, type, status, week number, full workout JSON, matched activity. |
| `plan_version_view` | One row per version: event type, time, human-readable description, changed workout ids. |

**Synchronous update.** `append` writes the events, the outbox rows and the projections in the
same database transaction, applying the projection after **every** event (exactly as a rebuild
does). Consequences:

- A query right after a command always sees the change (no eventual consistency for the user).
- If the projection update fails, the events are not stored either.
- The cost is a slightly longer write transaction; plans are small (≤ 26 weeks, ≤ ~180 workouts),
  so this is not a concern here.

Version history (`/versions/{v}`) and comparison (`/compare`) replay the stream up to the
requested versions: history is always derived from the events, never stored twice.

## Rebuild and verification

```bash
make rebuild-projections            # runcloud-infrastructure (running stack)
make rebuild-projections PLAN_ID=…  # one plan
make verify-projections             # compare the read model with a fresh replay; exit 1 on differences
```

`rebuild` deletes the projections of the selected plans and replays their events one by one
(plans whose final state is not active first, so the one-active-plan index never conflicts).
`verify` takes a snapshot of the projections, rebuilds inside a transaction that is rolled back,
and compares.

Verified (integration tests and on the running stack): the read model after normal command
processing equals a rebuild; deleting `workout_view`, part of `plan_version_view` and
corrupting `plan_view` is detected by `verify` and fully recovered by `rebuild`; rebuilding
twice changes nothing; earlier events stay byte-for-byte unchanged when new ones are appended.

## Restore

Restoring version *v* appends **one new event** `plan.restored` (the version counter only grows).
The future schedule of version *v* replaces the current future schedule. **Completed workouts and
past dates are never changed**: past or completed workouts in the current plan are kept, and
workouts of version *v* that would land on a past date or on a kept workout's date are not
brought back. If nothing would change, the restore is refused (`409 no_changes`).

## AI Coach proposals

An approved AI Coach proposal is applied as **one** event, `plan.proposal_applied`, whatever the
number of operations: one version, atomic, with the proposal id, the approved operations and the
resulting workouts. Added workouts get deterministic ids derived from the proposal id, so replay
and rebuild produce the same plan. An `applied_proposals` table (written in the same transaction)
makes applying idempotent per proposal id; it is a technical index, not part of the read model.
Undo is a normal restore of the previous version ([workflow](plan-change-workflow.md)).

## Event versioning

`schema_version` is per event type (all are 1 in Milestones 4–5). A breaking payload change gets a
new version and an upcaster in `parse_payload`, so old events in the store remain readable. Kafka
consumers receive the same `event_type` and `schema_version` in the shared envelope.
