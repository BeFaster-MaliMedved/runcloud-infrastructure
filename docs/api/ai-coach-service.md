# AI Coach Service API

Base path through Kong: **`/api/coach`** (e.g. `http://localhost:8000/api/coach/v1/conversations`).
Every `/v1` endpoint needs an Entra access token (`Authorization: Bearer …`, scope
`RunCloud.Access`); everything is scoped to the caller: other users' resources answer `404`.
Errors use the common shape `{"error": {"code", "message", "request_id", "details"?}}`; the
messages are written for end users and shown as-is by the frontend. OpenAPI:
`/api/coach/docs`.

## Conversations

| Method | Path | Description |
|---|---|---|
| POST | `/v1/conversations` | `{"title": null}` → `201` conversation (title defaults to "New conversation" and is set from the first message) |
| GET | `/v1/conversations?page=&page_size=&archived=` | Your conversations, most recently active first (`archived=true` lists archived ones) |
| GET | `/v1/conversations/{id}` | One conversation |
| PATCH | `/v1/conversations/{id}` | `{"title": "…"}` and/or `{"archived": true\|false}` |
| DELETE | `/v1/conversations/{id}` | `204`; deletes its messages and rejects its open proposals (applied changes stay in the plan) |
| GET | `/v1/conversations/{id}/messages?limit=&before=` | History, oldest first, `{"items", "has_more"}`; `before` = a message id for older pages |
| POST | `/v1/conversations/{id}/messages` | Send a message and get the coach's answer (synchronous, may take seconds with a real model) |

### Send a message

```json
POST /api/coach/v1/conversations/{id}/messages
{"content": "I can't run on Wednesday.", "client_message_id": "1f6c…", "time_zone": "Europe/Ljubljana"}

→ 201
{
  "user_message":      {"id": "…", "role": "user", "content": "I can't run on Wednesday.", …},
  "assistant_message": {"id": "…", "role": "assistant", "intent": "plan_modification",
                        "content": "I can move your tempo run to Thursday …",
                        "proposal_id": "…", "provider": "mock", "model": "runcloud-mock-coach-v1",
                        "total_tokens": 0, "duration_ms": 12,
                        "context": {"summary": {…}, "workout_refs": [{"id": "…", "label": "Wed 2026-12-16 · Tempo run"}],
                                    "assumptions": ["Wednesday = 2026-12-16"]}},
  "proposal": { … see below, or null },
  "context":  {"sources": {"profile": "ok", "plan": "ok", "activities": "not_requested", "feedback": "none"},
               "race": "City 10K", "race_date": "2027-02-01", "weeks_to_race": 7.4,
               "plan_id": "…", "plan_version": 7, "current_week": 3, "total_weeks": 10,
               "upcoming_workouts": 9, "recent_activities": 0, "last_run": null,
               "workout_ids": […], "activity_ids": […]}
}
```

- `client_message_id` (optional UUID) makes sending **idempotent**: a resend with the same id
  returns the stored answer, or retries the answer if the previous attempt failed.
- `time_zone` (IANA) resolves "today", "tomorrow", weekday names; default: the plan's time zone.
- Source states: `ok`, `none` (nothing there, e.g. no active plan), `unavailable` (service
  down: the coach answers without it and says so), `not_requested` (not needed for this message).
- Message fields: `role` (`user`/`assistant`/`status`), `status` (`complete`/`error`),
  `intent` (`general_question`, `training_explanation`, `workout_feedback`,
  `plan_modification`, `clarification_required`, `unsupported`), `reply_to_id`, `error_code`.

| Status | Code | When |
|---|---|---|
| 409 | `conversation_archived` | Restore the conversation first |
| 422 | `empty_message`, `message_too_long` | More than `COACH_MAX_MESSAGE_CHARS` (2000) |
| 429 | `rate_limited` (`Retry-After`), `budget_exceeded` | Per-user limits |
| 502 | `llm_invalid_output` | The model's output failed the schema even after one repair |
| 503 | `llm_unavailable` | Model unreachable/timeout/rate-limited after bounded retries |

On `502`/`503` the user message and an assistant message with `status: "error"` are stored
(`details.user_message_id`, `details.assistant_message_id`); **the plan is never changed**.

## Proposals

| Method | Path | Description |
|---|---|---|
| GET | `/v1/proposals/{id}` | The proposal (expiry and an unknown application result are reconciled on read) |
| POST | `/v1/proposals/{id}/accept` | Explicit approval: apply through the Training Plan Service. **Idempotent**: accepting an accepted proposal returns it unchanged |
| POST | `/v1/proposals/{id}/reject` | Reject; the plan stays unchanged |
| POST | `/v1/proposals/{id}/revalidate` | Validate again a proposal left in `draft` because the Training Plan Service was down |

```json
{
  "id": "…", "status": "ready_for_review", "conversation_id": "…", "source_message_id": "…",
  "plan_id": "…", "base_version": 7, "schema_version": 1,
  "summary": "Move Tempo run from Wednesday 16 Dec to Thursday 17 Dec.",
  "operations": [{"op": "reschedule", "workout_id": "…", "new_date": "2026-12-17"}],
  "assumptions": ["Wednesday = 2026-12-16"], "conflicts": [],
  "validation": {"valid": true, "errors": [], "warnings": [{"code": "not_training_day", …}],
                 "changes": [{"op": "reschedule", "workout_id": "…", "before": {workout}, "after": {workout}}],
                 "current_version": 7},
  "last_error": null, "created_at": "…", "expires_at": "…",
  "approved_at": null, "decided_at": null, "applied_version": null, "can_regenerate": false
}
```

Statuses: `draft`, `validating`, `ready_for_review`, `invalid`, `applying`, `accepted`,
`rejected`, `expired`, `stale` ([workflow](../architecture/plan-change-workflow.md)).
`can_regenerate` is true for `stale`/`expired`/`invalid` proposals of a conversation.

| Status | Code | When |
|---|---|---|
| 404 | `proposal_not_found` | Missing or another user's |
| 409 | `proposal_stale` | The plan changed after the proposal (`details.base_version`, `details.current_version`); nothing applied |
| 409 | `proposal_rejected`, `proposal_expired`, `proposal_invalid` | Closed proposal |
| 409 / 422 | `proposal_invalid` | The Training Plan Service rejected it for the current plan (`details` = issues) |
| 409 | `proposal_not_validated`, `proposal_not_draft`, `proposal_accepted`, `proposal_closed` | Wrong state for the action |
| 503 | `application_unknown` | Apply sent but not confirmed: retry accept (never applied twice) |
| 503 | `dependency_unavailable` | Training Plan Service unreachable (revalidate, reject while `applying`) |

## Feedback

| Method | Path | Description |
|---|---|---|
| POST | `/v1/feedback` | `{"activity_id", "workout_id"?, "perceived_exertion": 1-10, "felt": "easier"\|"as_expected"\|"harder", "difficulty"?: 1-5, "comment"?: ≤1000 chars}` → `201` |
| GET | `/v1/feedback?activity_id=&page=&page_size=` | Your feedback, newest activity first |
| PATCH | `/v1/feedback/{id}` | Change any of the fields above (not `activity_id`) |
| DELETE | `/v1/feedback/{id}` | `204` |

The activity must be one of yours (checked through the Activity Service: `404
activity_not_found`, `503 dependency_unavailable`). One feedback entry per activity (`409
feedback_exists`, `details.id`). Feedback is context for the coach; it never changes the plan.

## Internal dependencies (not called by clients)

The coach calls, with the caller's token: User Service `GET /v1/me/preferences`,
`/v1/me/unavailability`; Activity Service `GET /v1/activities`, `/v1/activities/{id}`; Training
Plan Service `GET /v1/plans/active`, `/v1/plans/{id}/calendar`, `/v1/plans/{id}/versions`, and the
internal proposal endpoints ([Training Plan Service API](training-plan-service.md#internal-ai-coach-proposals)).

## Health

`/`, `/health/live`, `/health/ready` (database) — unauthenticated, as for every service.
