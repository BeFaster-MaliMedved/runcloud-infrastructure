# Analytics projections and formulas

All tables live in `progress_db` (Progress Service, migration `0002`). Units: metres, seconds,
seconds per km. "Not available" is `null`, never a fake `0` or `100 %`.

## Projections

| Table | Key | Content | Updated from |
|---|---|---|---|
| `activity_projections` | `activity_id` (unique), index `(user_key, local_date)` | `source`, `activity_type`, `local_date`, `start_time`, `distance_m`, `moving_duration_s`, `elapsed_duration_s`, `average_heart_rate`, `deleted` (tombstone), `source_updated_at` | `activity.imported` / `updated` / `deleted`; rebuild via gRPC |
| `plan_projections` | `plan_id` | `status`, `time_zone`, `start_date`, `end_date`, `activated_at`, `ended_at`, `version` | `plan.*`; rebuild via snapshot |
| `workout_projections` | (`plan_id`, `workout_id`), index `(user_key, scheduled_date)` | `scheduled_date`, `workout_type`, `planned_distance_m`, `planned_duration_s`, `status`, `completion_source`, `matched_activity_id`, `removed`, `source_plan_version` | `plan.created` / `restored` / `proposal_applied`, `workout.*` |
| `weekly_progress` | (`user_key`, `week_start`) | `run_count`, `active_days`, `distance_m`, `moving_duration_s`, `elapsed_duration_s`, `pace_distance_m`, `pace_time_s`, `pace_elapsed_runs`, `planned_workouts`, `planned_distance_m`, `completed_workouts` | Recomputed for every week an event touched |
| `monthly_progress` | (`user_key`, `year`, `month`) | Same volume and pace fields | Recomputed for every month an activity event touched |
| `processed_events` | `event_id` | type, topic, outcome (`applied` / `stale` / `parked` / …) | Every handled event (idempotency) |
| `parked_plan_events` | `event_id`, unique (`plan_id`, `plan_version`) | Full envelope | Plan events that arrived before an earlier version |
| `dead_letter_events` | id | topic/partition/offset, event id/type, user, reason, error, truncated raw message | Invalid or repeatedly failing messages (operators only) |
| `consumer_offsets`, `worker_heartbeats`, `user_sync` | | Lag, worker liveness, per-user last event / processing / rebuild time | Freshness |
| `rebuild_runs` | id | source, scope, status, users done/failed, counts, mismatches, details | Rebuild CLI |

### Ordering rules

- **Activities**: one topic keyed by user, so ordered per user. In addition every row keeps the
  version of the state it holds (`source_updated_at` = event `occurred_at`, or the Activity
  Service's `updated_at` when rebuilt); an older event never overwrites newer state, and a
  deleted activity is a tombstone, so a late `activity.updated` cannot resurrect it. A delete of
  an unknown activity is a no-op.
- **Plans and workouts**: two topics that are not ordered relative to each other. Every event
  carries `plan_version`; the projector applies version `n+1` only after `n`. Lower versions are
  `stale` (already reflected), higher ones are parked and applied as soon as the gap is filled.
- **Concurrency**: each message is one transaction holding a per-user advisory lock
  (`pg_advisory_xact_lock(hashtext(user_key))`), the same lock a rebuild of that user takes.

## Definitions

| Term | Definition |
|---|---|
| Week | ISO week, Monday to Sunday, of the activity's **local date** (computed by the Activity Service from the run's own UTC offset; a run at 23:30 local time counts for that day) |
| Month | Calendar month of the local date |
| Run | A non-deleted activity in `activity_projections` (every activity the Activity Service imports is a run) |
| Active day | A distinct local date with at least one run |
| Run workout | A planned workout whose type is not `rest` and that is not removed |
| Plan active on a date | `activated_at` local date ≤ date, and (no `ended_at` or date < `ended_at` local date), in the plan's time zone |
| Today | The current date in the **plan's** time zone (adherence) or the user's active plan's time zone (overview, streak); UTC without a plan |

## Formulas

### Volume (weekly and monthly)

- `run_count` = runs; `active_days` = distinct local dates.
- `distance_m` = Σ distance; `average_distance_m` = distance / run_count (null without runs).
- `moving_duration_s` and `elapsed_duration_s` are **separate sums; they are never mixed**.
- Monthly change: `distance_change_m` = this − previous month; `distance_change_pct` =
  change / previous × 100, null when the previous month had no distance.

### Pace

**Duration convention.** A run's *pace time* is its **moving duration**. A run without a recorded
moving duration uses its recorded (elapsed) duration instead: this is the case for manual
entries, where the runner types a single run time that the Activity Service stores as elapsed
duration. Such runs are counted in `pace_elapsed_runs` and each run reports its `pace_basis`
(`moving` / `elapsed`), so the mix is always visible, never silent. Runs with zero distance or no
duration at all have no pace and are excluded.

```
average pace (s/km) = Σ pace_time_s / (Σ pace_distance_m / 1000)      over runs with a pace
```

This is distance-weighted (total time / total distance), **not** an average of per-run paces:
10 km in 50:00 plus 5 km in 30:00 is 80:00 / 15 km = 5:20 min/km, not the 5:30 an unweighted
mean of 5:00 and 6:00 would give. Null when no run in the period has a pace.

A faster average does not by itself mean better fitness: run types (easy, tempo, intervals),
terrain and conditions differ. The UI says so next to the chart.

### Frequency

- Runs per week / month: `run_count` of each period; average runs per week = runs / weeks in
  the range.
- `weeks_with_runs`: weeks in the range with at least one run.
- `current_streak_weeks`: consecutive weeks with at least one run, ending with the current week
  (or the previous week while the current one has no run yet); looks back at most 104 weeks.
- Duplicates are impossible by construction (events deduplicated by id, activities by
  `activity_id`).

### Training adherence

```
eligible  = run workouts of plans that were active on the workout's date,
            scheduled before today (plan time zone)  OR  already completed
completed = eligible workouts with status "completed" (manual or matched to an activity)
missed    = eligible − completed
adherence = completed / eligible × 100          (null when eligible = 0)
```

- Rest days, removed workouts and workouts of a plan before its activation or after it was
  archived / completed / replaced do not count (unless completed).
- A workout is counted on its **current** date: rescheduling moves it; a rescheduled workout
  that is not yet due is not missed.
- Future workouts are `upcoming`, never missed.
- `completed_distance_m` = distance of the activities matched to completed workouts, each
  activity counted once.
- Additional metrics: completed manually vs. with a recorded run, planned distance of eligible
  workouts.

### Planned versus actual (per ISO week)

- `planned_distance_m` / `planned_workouts`: run workouts scheduled in the week (plans active
  on the date), due or not.
- `actual_distance_m`: all runs of the week, planned or not.
- `completed_as_planned`: completed eligible workouts whose matched run is within ±10 % of the
  planned distance, or completed manually / without a planned distance.
- `completed_different_distance`: matched run more than 10 % off the planned distance.
- `missed_workouts`: as in adherence; `unplanned_runs`: runs not matched to a completed workout;
  `completion_pct`: completed / eligible × 100 (null when nothing was due).

## Aggregation strategy

Weekly and monthly volume are stored and recomputed incrementally: each event collects the dates
it changed (old and new date for moves and edits, every workout date of a plan on activation or
archival) and recomputes exactly those periods from the projection rows with indexed aggregate
queries, in the same transaction. Recomputing from the projection (rather than adding deltas)
makes every recomputation idempotent and self-healing. A rebuild recomputes every period of the
user. Adherence and planned-versus-actual are computed at query time because "due" depends on the
current date; they are bounded by the query range.
