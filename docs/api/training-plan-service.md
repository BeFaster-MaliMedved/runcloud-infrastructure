# Training Plan Service API

Public base URL (through Kong): **`http://localhost:8000/api/training`**. Kong strips the prefix,
so the service serves `/v1/...`. Full OpenAPI: `/api/training/docs`, `/api/training/openapi.json`.

All `/v1` endpoints require `Authorization: Bearer <Entra access token>` with the
`RunCloud.Access` scope. The caller is identified only by the token; another user's resources
answer `404`. Errors: `{"error": {"code", "message", "request_id", "details"?}}`. Request bodies
reject unknown fields (`422`). Dates are local `YYYY-MM-DD`; distances in metres; durations in
seconds; paces in seconds per km.

## Race goals

| Method | Path | Description |
|---|---|---|
| GET | `/v1/races` | All race goals, newest first |
| POST | `/v1/races` | Create → `201`. `409 active_race_exists` unless `replace_active: true` (archives the current goal) |
| GET | `/v1/races/active` | The active goal (`404` if none) |
| GET | `/v1/races/{id}` | One goal |
| PATCH | `/v1/races/{id}` | Change the **active** goal (`409 race_not_active` otherwise). Drafts generated before become stale |

```json
POST /api/training/v1/races
{"name": "City 10K", "distance": "10k", "race_date": "2027-02-14", "target_time_s": 2970}
```

`distance`: `5k`, `10k`, `half_marathon`, `marathon`, `custom` (+ `custom_distance_m`).
Optional `experience_override`: `beginner` | `intermediate` | `advanced`. Implausible targets
(paces outside 2:30–15:00 /km) are refused (`422`).

## Generation

| Method | Path | Description |
|---|---|---|
| POST | `/v1/plans/generate` | `{"time_zone": "Europe/Ljubljana"}` (optional `race_goal_id`) → **`202`** with the job. Optional `Idempotency-Key` header: the same key returns the same job |
| GET | `/v1/plans/jobs` | Recent jobs |
| GET | `/v1/plans/jobs/{id}` | Job status (poll) |
| DELETE | `/v1/plans/jobs/{id}` | Cancel a queued/running job (`409 job_finished` otherwise) |

Job `status`: `queued` → `running` → `validating` → `completed` (with `draft_id`) · `retry_pending`
(transient provider problem; `next_attempt_at`) · `failed` (`error.code`, `error.message`) ·
`cancelled`. `warnings` carries context warnings (short preparation, ambitious target, …).

| Refusal | Code |
|---|---|
| No active race goal | `409 no_active_race` |
| A job is already active | `409 generation_in_progress` |
| Daily limit / too soon after the last request | `429 generation_limit` / `429 generation_too_frequent` |
| Same `Idempotency-Key` with a different request | `409 idempotency_conflict` |
| The context makes a plan impossible (e.g. no training days, race during unavailability) | `422 context_invalid` with `details` (issue list) |
| User/Activity Service unreachable / error / rejected the token | `503 dependency_unavailable` / `502 dependency_error` / `401`·`403 dependency_auth` (passed through) |

## Drafts

| Method | Path | Description |
|---|---|---|
| GET | `/v1/plans/drafts` | Drafts, newest first |
| GET | `/v1/plans/drafts/{id}` | Preview: weeks, workouts, warnings, provider/model, `stale_reason` |
| POST | `/v1/plans/drafts/{id}/accept` | `{"replace_active_plan": false}` → `201` `{"plan_id", "version": 2, "created": true}`; accepting again returns `200` with `created: false` (idempotent) |
| DELETE | `/v1/plans/drafts/{id}` | Discard → `204` |

Accept refusals: `409 active_plan_exists` (`details.active_plan_id`; retry with
`replace_active_plan: true` after asking the user), `409 draft_stale` (race goal changed or draft
expired), `409 draft_discarded`, `409 draft_invalid` (no longer passes validation).

## Plans and calendar (read model)

| Method | Path | Description |
|---|---|---|
| GET | `/v1/plans` | All plans (active, archived, completed) |
| GET | `/v1/plans/active` | The active plan (`404` if none) |
| GET | `/v1/plans/{id}` | One plan: status, `version`, race, dates, summary, weeks, counts |
| GET | `/v1/plans/{id}/calendar?from=&to=` | Workouts in a range of at most 62 days, with week totals and `today` |
| GET | `/v1/plans/{id}/workouts/{workout_id}` | One workout |

Workout fields: `id`, `date`, `type`, `title`, `description`, `distance_m`, `duration_s`, `pace`
(`min_s_per_km`, `max_s_per_km`), `intensity`, `segments[]`, `status` (`planned`/`completed`),
`completion`, `week_number`, `editable` (planned and in the future), `missed` (planned and past),
`activity` (matched run).

## Commands (change a plan)

Every command carries `expected_version` (the plan `version` the client saw). If the plan changed
meanwhile: `409 version_conflict` with `details.current_version`. Add `?dry_run=true` to get the
validation result (`applied: false`) without saving. Result: `{"plan_id", "version", "applied",
"warnings", "workout"}`.

| Method | Path | Description |
|---|---|---|
| PATCH | `/v1/plans/{id}/workouts/{workout_id}` | Change date (reschedule), type, title, description, distance, duration, pace, intensity, segments |
| POST | `/v1/plans/{id}/workouts` | Add a workout on a free future date → `201` |
| DELETE | `/v1/plans/{id}/workouts/{workout_id}?expected_version=` | Remove a future workout (not the race) |
| POST | `/v1/plans/{id}/workouts/{workout_id}/complete` | Manual completion (today or earlier) with optional `note`. Completing the race completes the plan and the race goal |
| POST | `/v1/plans/{id}/archive` | End the plan |
| POST | `/v1/plans/{id}/restore` | `{"version": 4, "expected_version": 7}` → new version with the future schedule of version 4 |

```json
PATCH /api/training/v1/plans/{id}/workouts/{workout_id}?dry_run=true
{"expected_version": 5, "date": "2027-01-12", "distance_m": 8000}
→ 200 {"applied": false, "version": 5, "warnings": [{"code": "not_training_day", "severity": "warning", …}], …}
```

Command refusals: `409 workout_locked` (completed, past, or the race), `409 plan_not_active`,
`409 no_changes` (restore without effect), `422 plan_validation` (structural errors: date outside
the plan, date already taken, invalid segments …; `details` lists the issues). Training-load rules
(training days, progression, back-to-back hard days, taper) are **warnings** for edits — see
[plan generation](../development/plan-generation.md#validation).

## History

| Method | Path | Description |
|---|---|---|
| GET | `/v1/plans/{id}/versions` | Versions, newest first: `version`, `event_type`, `occurred_at`, `description`, `changed_workout_ids` |
| GET | `/v1/plans/{id}/versions/{v}` | The plan's workouts as they were at version *v*, with `changes_from_previous` |
| GET | `/v1/plans/{id}/compare?from=&to=` | Schedule difference: `added`, `removed`, `changed` (`fields`, `before`, `after`) |

## Activity matching

| Method | Path | Description |
|---|---|---|
| GET | `/v1/matches?status=` | Matching state of the user's activities: `matched`, `suggested` (with `reason` and `candidate_workout_ids`), `unmatched`, `dismissed` |
| POST | `/v1/matches/{activity_id}/confirm` | `{"workout_id": …}`: match to this workout (`409 workout_already_matched` if it has another run) |
| POST | `/v1/matches/{activity_id}/reject` | Not a planned workout → `204`; also undoes an automatic match |

## Internal: AI Coach proposals

Called **only by the AI Coach Service**, never by clients: `/api/*/internal` is blocked at Kong
(404). Each request needs the user's bearer token (relayed by the coach, so ownership is checked
as usual) **and** `X-Internal-Token: <INTERNAL_COACH_TOKEN>` (≥ 32 characters, compared in
constant time; `401` if wrong). Without a configured secret the endpoints answer `503
not_configured`. Contract and states: [plan-change workflow](../architecture/plan-change-workflow.md).

| Method | Path | Description |
|---|---|---|
| POST | `/internal/v1/proposals/validate` | Body: proposal (`schema_version` 1, `proposal_id`, `plan_id`, `base_version`, `operations` 1–40, `origin`). → `200 {"proposal_id", "plan_id", "base_version", "current_version", "valid", "errors", "warnings", "changes": [{"op", "workout_id", "before", "after"}]}`. Nothing is saved |
| POST | `/internal/v1/proposals/apply` | Same body + `approved_at`. → `200 {"proposal_id", "plan_id", "status": "applied" or "already_applied", "base_version", "applied_version", "warnings"}` |
| GET | `/internal/v1/proposals/{proposal_id}` | `200` (as above, `already_applied`) if applied; `404 not_applied` otherwise |

| Status | Code | When |
|---|---|---|
| 404 | `plan_not_found`, `proposal_not_found` | Missing or another user's |
| 409 | `stale_proposal` | `base_version` ≠ current version (`details.base_version`, `details.current_version`) |
| 409 | `plan_not_active` | The plan is archived or completed |
| 409 | `conflict` | The proposal id was already applied to another plan |
| 422 | `plan_validation` | Apply only: the proposal would make the plan invalid (`details` = issues) |
| 422 | `validation_error` | Body does not match the schema (unknown fields, wrong op, > 40 operations …) |

Issue codes and the training-load rules that are errors for AI proposals: see the
[workflow](../architecture/plan-change-workflow.md#validation-training-plan-service).

## Health

`/health/live`, `/health/ready` (database), `/` — unauthenticated, as for every service.
