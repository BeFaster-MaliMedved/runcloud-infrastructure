# Training plan events (`runcloud.training-plans`, `runcloud.workouts`)

Producer: **Training Plan Service** (`producer: "training-service"`). Each event is first stored in
the plan's event store (`plan_events`) and the outbox in the same transaction, then published by
the training worker. Consumer of `runcloud.activities`: see [activity-events.md](activity-events.md).

| Topic | Event types |
|---|---|
| `runcloud.training-plans` | `plan.created`, `plan.activated`, `plan.archived`, `plan.completed`, `plan.restored`, `plan.proposal_applied` |
| `runcloud.workouts` | `workout.added`, `workout.updated`, `workout.rescheduled`, `workout.removed`, `workout.completed`, `workout.activity_matched`, `workout.activity_unmatched` |

## Message format

The shared envelope v1 (`contracts/src/runcloud_contracts/schemas/event-envelope.v1.json`):

| Field | Value |
|---|---|
| `event_id` | The event's id in the event store (consumers deduplicate on it) |
| `event_type`, `schema_version` | As below; all `1` in Milestone 4 |
| `occurred_at` | When the event was appended |
| `correlation_id` | `X-Request-ID` of the request (or of the consumed activity event) |
| `causation_id` | For `workout.activity_*` caused by an activity event: that event's `event_id` |
| `user_id` | `tid:oid` of the plan owner |
| `aggregate_id` | The plan id |
| Kafka key | `user_id` (all events of a user in one partition, in order) |

Every payload starts with `plan_id` and `plan_version` (the aggregate version this event created),
followed by the event fields. Payloads contain plan data only — never prompts, model responses or
credentials (checked in the service tests and through the deployed stack).

## Plan events

| Event | Payload (besides `plan_id`, `plan_version`) |
|---|---|
| `plan.created` | `race` (race goal snapshot: id, name, distance_m, race_date, target_time_s), `content` (start/end date, time zone, constraints, weeks, workouts), `generated_by` (`provider`, `model`, `draft_id`, `job_id`) |
| `plan.activated` | `replaced_plan_id` (or null) |
| `plan.archived` | `reason` (`replaced` / `user` / `race_goal_ended`), `replaced_by_plan_id` |
| `plan.completed` | `race_workout_id` |
| `plan.restored` | `restored_from_version`, `workouts` (the resulting schedule), `preserved_workout_ids`, `restored_workout_ids`, `removed_workout_ids` |
| `plan.proposal_applied` | `proposal_id`, `origin` (`ai_coach`), `conversation_id`, `source_message_id`, `approved_at`, `previous_version`, `operations` (the approved proposal, schema v1), `upserted` (resulting workouts that were added or changed), `removed_workout_ids`. One event per applied AI Coach proposal, whatever the number of operations; `causation_id` = the proposal id ([workflow](../architecture/plan-change-workflow.md)) |

## Workout events

| Event | Payload |
|---|---|
| `workout.added` | `workout` |
| `workout.updated` | `workout` (after the change), `changed_fields`, `previous_date` |
| `workout.rescheduled` | `workout_id`, `from_date`, `to_date` (a pure date change) |
| `workout.removed` | `workout_id` |
| `workout.completed` | `workout_id`, `completion` (`source: "manual"`, `completed_at`, `note`) |
| `workout.activity_matched` | `workout_id`, `activity_id`, `decided_by` (`auto`/`user`), `completion`, `activity` (`local_date`, `distance_m`, `duration_s`) |
| `workout.activity_unmatched` | `workout_id`, `activity_id`, `decided_by`, `reason` (`activity_deleted`, `activity_date_changed`, `rejected_by_user`, `moved_by_user`) |

A `workout` object: `id`, `date`, `type`, `title`, `description`, `distance_m`, `duration_s`,
`pace` (`min_s_per_km`, `max_s_per_km`), `intensity`, `segments[]`, `status`, `completion`.

Example (`runcloud.workouts`):

```json
{
  "envelope_version": 1,
  "event_id": "0b6f…", "event_type": "workout.activity_matched", "schema_version": 1,
  "occurred_at": "2026-12-10T08:15:02Z", "producer": "training-service",
  "correlation_id": "it-3f2a…", "causation_id": "7d1e…",
  "user_id": "11111111-…:9c0d…", "aggregate_id": "d414…",
  "payload": {
    "plan_id": "d414…", "plan_version": 4,
    "workout_id": "8355…", "activity_id": "a1b2…", "decided_by": "auto",
    "completion": {"source": "activity", "completed_at": "2026-12-10T08:15:02Z", "activity_id": "a1b2…", "note": null},
    "activity": {"local_date": "2026-12-13", "distance_m": 14000.0, "duration_s": 3600.0}
  }
}
```

## Delivery guarantees

- **At least once**, per-user ordering (key = user). A publishing failure leaves the outbox row
  `pending` with backoff (`attempts`, `next_attempt_at`, `last_error`); nothing is lost while Kafka
  is down. Consumers must deduplicate on `event_id`.
- The event store is the source of truth: Kafka events are notifications for other services
  (Progress and Coach, later milestones). There are no consumers of these topics yet.

## Consuming `runcloud.activities`

Consumer group `training-service`. For each message: envelope v1 is validated; the `event_id` is
recorded in `processed_messages` in the same transaction as its effect (duplicates are skipped);
unknown event types are acknowledged and ignored; invalid messages are stored in
`failed_messages` and skipped; processing errors are retried with exponential backoff
(`CONSUMER_MAX_ATTEMPTS`), and if even recording the failure is impossible (database down) the
consumer seeks back so the message is delivered again. Offsets are committed manually after
handling.

## Versioning

As for all RunCloud events: a breaking payload change increments `schema_version`, consumers accept
the versions they know. Stored events keep their version; when a version 2 is introduced, the service will upcast
version 1 events while replaying (none exist yet).
