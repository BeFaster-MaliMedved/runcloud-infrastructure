# Progress Service Kafka consumers

The `progress-worker` (consumer group `progress-service`, `auto.offset.reset=earliest`,
`enable.auto.commit=false`) consumes three topics. Envelope v1 and the producers' payloads are
defined in [activity events](activity-events.md) and [training plan events](training-plan-events.md);
the consumer validates the envelope and the fields it uses (unknown extra fields are ignored,
`schema_version` other than 1 is rejected).

| Topic | Event types handled | Effect |
|---|---|---|
| `runcloud.activities` | `activity.imported`, `activity.updated` | Upsert `activity_projections` (last writer wins on `occurred_at`); recompute old and new week/month |
| | `activity.deleted` | Tombstone; recompute its week/month. Unknown activity: no-op |
| | `activity.sync.*` | Ignored (counted as `ignored`) |
| `runcloud.training-plans` | `plan.created` | Plan (status `draft`) + all workouts |
| | `plan.activated` | Status `active`, `activated_at`; recompute the plan's weeks |
| | `plan.archived`, `plan.completed` | Status, `ended_at` (replaced plans are archived with reason `replaced`) |
| | `plan.restored` | Workouts = exactly the restored set (others marked removed) |
| | `plan.proposal_applied` | Upserted workouts + removed ids (AI Coach changes) |
| `runcloud.workouts` | `workout.added`, `workout.updated` | Upsert the workout (old and new week recomputed) |
| | `workout.rescheduled` | New date |
| | `workout.removed` | Marked removed |
| | `workout.completed`, `workout.activity_matched` | Completed (manual / activity, matched activity id) |
| | `workout.activity_unmatched` | Back to planned |

## Processing guarantees

1. **One transaction per message**: per-user advisory lock → `processed_events` claim → projection
   changes → aggregates of the affected periods → `user_sync`. Then the offset is committed (once
   per batch, only up to messages whose transaction committed).
2. **Idempotent**: a re-delivered event id is `duplicate` and changes nothing.
3. **Ordered plan versions**: plan events are applied in `plan_version` order across both topics;
   an early version is `parked` in `parked_plan_events` and applied when the gap fills; an
   already-reflected version is `stale`.
4. **Out-of-order activity states**: an older state never overwrites a newer one; deleted
   activities stay deleted.
5. **Poison messages**: invalid JSON/envelope/payload, an event that would touch another user's
   rows, or an unsupported schema version is dead-lettered at once. Other errors are retried
   (`CONSUMER_MAX_ATTEMPTS`, exponential backoff up to 30 s) and then dead-lettered. If the
   database cannot even store the dead letter, nothing is committed and the consumer seeks back.
6. **Restart**: resumes from the committed offsets; at most the last batch is delivered again and
   deduplicated.

Dead letters (`python -m app.cli dead-letters`) show topic, partition, offset, event type, user
and the error; the stored copy of the message is truncated and never shown to users. A user
with dead letters since their last rebuild sees the `incomplete` freshness state; recovery is a
rebuild of that user ([analytics rebuild](../development/analytics-rebuild.md)).

## Event contract notes (found while implementing Milestone 6)

- **Outbox republishing (fixed)**: the Activity and Training Plan services identified Kafka
  delivery reports by reading the message headers, which librdkafka does not include in delivery
  reports. Every successful delivery therefore looked failed and was republished with backoff (up
  to 290 copies per event in local Kafka). Consumers stayed correct because they deduplicate by
  event id, but topics grew and a new consumer group had a large backlog. Both publishers now
  bind the event id to each delivery callback, and the test fakes behave like librdkafka.
- Manual activities carry no `moving_duration_s` (only `elapsed_duration_s`); see the pace
  duration convention in [analytics projections](../architecture/analytics-projections.md).
- `workout.activity_matched` carries a summary of the matched activity (`activity.local_date`,
  `distance_m`, `duration_s`); the Progress Service ignores it and uses its own activity
  projection, so a later edit of the run is reflected.
- Plan and workout events are on two topics with no ordering between them; consumers must order
  by `plan_version` (as done here).

## Verification

`runcloud-progress-service/tests/integration/test_projections.py` and `test_consumer.py` (real
PostgreSQL, fake Kafka consumer) cover every event type, duplicates, out-of-order versions,
invalid events, transaction failures, retries, dead letters, offset commit rules, restart and
lag recording. `tests/integration/test_progress.py` here runs the real chain: manual runs through
the gateway, edits and deletes, a generated plan, and a run matched by the training worker, all
observed through GraphQL.
