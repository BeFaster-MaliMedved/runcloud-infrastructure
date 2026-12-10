# Plan generation: context, rules and validation

How the Training Plan Service turns a race goal into a plan, and which rules every plan (generated
or edited) must follow. Code: `app/domain/context.py`, `app/domain/validation.py`,
`app/providers/mock.py`, `app/providers/prompts.py`.

## Conventions

- Units: metres, seconds, paces in seconds per km. Calendar dates are local dates in the time zone
  the user generated the plan in.
- Weeks run Monday–Sunday. Week 1 is the (possibly partial) week containing the start date.
- Start date: tomorrow in the user's time zone (or the race date if that is earlier). The plan
  ends on race day with exactly one `race` workout.
- Workout types: `easy`, `long`, `tempo`, `intervals`, `recovery`, `rest`, `race`. Hard sessions:
  `long`, `tempo`, `intervals`, `race`.

## Context

Collected when generation is requested (token relay, see the
[architecture](../architecture/training-plan-service.md#decisions)) and stored on the job:

| Input | Source |
|---|---|
| Race distance, date, target time, optional experience override | Active race goal |
| Experience, training days, long-run day, runs per week | User Service preferences |
| Unavailable periods | User Service |
| Last `HISTORY_DAYS` (30) days of runs | Activity Service → weekly volumes, longest run, average pace, inferred experience |

Experience: override → declared → inferred from history (`experience_source` says which).

**Blocking problems** (`422 context_invalid`, no job): race date not in the future, race too far
(> `MAX_PLAN_WEEKS`), no or invalid training days, long-run day not a training day, more runs per
week than training days, race inside an unavailable period, no available day left.

**Warnings** (shown on the job and draft): little availability, very short / short preparation
compared with the recommended weeks for the distance, unknown experience, no recent history,
ambitious target compared with recent paces (Riegel prediction), ambitious distance compared with
recent volume.

## Validation

`validate_plan` runs on every generated plan, before acceptance (again), and on every edit (dry
run or not).

| Rule | Generation | Edit |
|---|---|---|
| Dates inside the plan period, unique workout ids, one workout per date | error | error |
| Exactly one race workout, on race day, with the race distance | error | error |
| Rest days have no distance, pace or segments; intervals have an interval segment; segment order (warmup first, cooldown last) | error | error |
| Paces 2:30–15:00 /km, pace range ≤ 3 min wide | error | error |
| Runs only on training days | error | **warning** |
| No run in an unavailable period | error | **warning** |
| Runs per week ≤ preference | error | **warning** |
| Weekly volume ≤ max(ref × (1 + `MAX_WEEKLY_INCREASE_PCT`), ref + `MAX_WEEKLY_INCREASE_KM`), ref = max(previous two weeks, baseline) | error | **warning** |
| Longest run grows by ≤ `MAX_LONG_RUN_STEP_KM` | error | **warning** |
| No two hard sessions on consecutive days; ≤ 1 long run a week | error | **warning** |
| Taper: race week (besides the race) ≤ 75 % of the peak week | error for plans ≥ 6 weeks, warning for 4–5 weeks | **warning** |
| Easy/long/recovery paces not faster than ~goal pace; no session much faster than goal pace | warning | warning |

In edit mode the training-load rules become warnings (the runner decides — e.g. moving a run to a
non-training day), problems on past dates are ignored, and structural rules stay errors. Dry runs
(`?dry_run=true`) return the same result without saving; the frontend shows it before saving.

Baseline without history depends on experience and distance (`BASE_WEEKLY_KM`, `BASE_LONG_KM`).

## Mock planner

`MockProvider` builds a plan from the same context, deterministically:

- Paces: target race pace from the goal, Riegel-adjusted; easy/long paces blended with recent
  average pace when history exists (a runner whose recent runs were slow gets easier easy runs).
- Volume: from the baseline, increasing within the limits, a cut-back week every fourth week,
  taper in the last one or two weeks.
- Long run on the preferred day and always the longest run of the week; quality sessions
  (tempo/intervals) never next to another hard day.

It is checked against the validator for 7,920 generated profiles (training days, runs per week,
experience, history, plan length, distance) with zero failures, and a parametrized subset runs in
the unit tests.

## Testing generation locally

```bash
cd runcloud-training-service
TEST_DATABASE_URL=… uv run pytest tests/integration/test_races_and_generation.py
```

`ScriptedProvider` in the tests returns chosen outputs per attempt (invalid JSON, wrong schema,
rule violations, transient errors) to test repair, retry, backoff, lease takeover and
cancellation without any network.
