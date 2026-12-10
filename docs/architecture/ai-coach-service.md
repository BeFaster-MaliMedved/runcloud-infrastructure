# AI Coach Service

The AI Coach Service (`runcloud-coach-service`, gateway prefix `/api/coach`) holds conversations
between a runner and an AI running coach, stores structured post-run feedback, and turns
natural-language change requests into **structured proposals**. The proposals are validated and
applied **only by the Training Plan Service**, and only after the runner approved them
([plan-change workflow](plan-change-workflow.md)).

## Responsibilities and boundaries

| The coach service does | The coach service never does |
|---|---|
| Store conversations, messages, feedback, proposals in `coach_db` | Connect to `user_db`, `activity_db` or `training_db` (its role cannot: database-per-service) |
| Retrieve context from other services' **APIs**, relaying the caller's token | Write to the plan or apply a change on its own |
| Ask an LLM (or the deterministic mock) for an answer in a strict JSON schema | Execute model output, follow instructions inside context or messages |
| Store a proposal and send it to the Training Plan Service for validation | Treat its own validation as authoritative |
| Send the approved proposal to the Training Plan Service and record the outcome | Change a plan without an explicit "accept" by the user |

```mermaid
flowchart LR
    fe["Frontend /coach"] -->|"/api/coach/v1 (Bearer)"| kong["Kong"] --> cs["coach-service"]
    cs --> cdb[(coach_db)]
    cs -->|"GET preferences, unavailability<br/>(token relay)"| us["user-service"]
    cs -->|"GET activities (token relay)"| as["activity-service"]
    cs -->|"GET active plan, calendar, versions<br/>(token relay)"| ts["training-service"]
    cs -->|"POST /internal/v1/proposals/validate · apply<br/>GET /internal/v1/proposals/{id}<br/>(token relay + X-Internal-Token)"| ts
    cs -.->|"chat completion (strict JSON schema)<br/>mock by default"| llm["LLM provider"]
    ts --> tdb[(training_db)]
    ts -->|"plan.proposal_applied"| kafka{{Kafka}}
```

## Data model (`coach_db`, migration `0002`)

| Table | Content | Notes |
|---|---|---|
| `conversations` | `user_key`, `title`, `archived_at` | Owner = Entra `tid:oid`; deleting cascades to messages and withdraws open proposals |
| `chat_messages` | role `user` / `assistant` / `status`, `content`, `status` (`complete`/`error`), `intent`, `reply_to_id`, `proposal_id`, provider/model, token `usage`, `duration_ms`, `context` (summary, workout references, assumptions) | `seq` identity for stable ordering; unique (`conversation_id`, `client_message_id`) for idempotent sending; **no prompts or raw model output stored** |
| `workout_feedback` | `activity_id`, optional `workout_id`, `activity_date`, `perceived_exertion` 1–10, `felt` (`easier`/`as_expected`/`harder`), optional `difficulty` 1–5, `comment` | Unique per user and activity; the activity must exist in the Activity Service (checked via its API) |
| `plan_change_proposals` | `plan_id`, `base_version`, `schema_version`, `operations`, `summary`, `assumptions`, `conflicts`, `validation` (the Training Plan Service's answer), `status`, `expires_at`, `approved_at`, `decided_at`, `applied_version`, `last_error` | Check constraints: `accepted` ⇒ `applied_version` and `approved_at`; `applying` ⇒ `approved_at` |

The coach stores ids of plans, workouts and activities owned by other services as plain values
(no foreign keys across services).

## Answering a message

1. **Checks:** conversation owned by the caller and not archived, message 1–2000 characters,
   rate limit (`COACH_MESSAGES_PER_MINUTE` assistant answers per minute, `429 rate_limited`) and
   daily token budget (`COACH_DAILY_TOKEN_BUDGET`, `429 budget_exceeded`).
2. **Idempotency:** a resend with the same `client_message_id` returns the stored answer
   instead of asking the model again; after a failed answer it retries the same user message.
3. **Context retrieval** (bounded, through APIs, with the caller's token):
   - always: active plan, workouts from `COACH_RECENT_DAYS` (14) back to `COACH_UPCOMING_DAYS`
     (21) ahead, the last 5 plan versions, the last 5 feedback entries;
   - only when the message needs it (keyword heuristic in `app/services/context.py`): runner
     preferences and unavailability (for change requests), up to `COACH_MAX_ACTIVITIES` (10)
     recent activities (for questions about runs, pace, fatigue …).

   Each source fails **independently** (`ok`, `none`, `unavailable`, `not_requested`): if the
   Activity Service is down the coach still answers from the plan and says activities are
   unavailable. The source states and a small summary (race, weeks to race, week *n* of *m*,
   plan version, counts) are stored with the answer and shown in the UI as context chips.
4. **Model call:** system prompt + context (as JSON data) + bounded history
   (`COACH_HISTORY_MESSAGES` 12 / `COACH_HISTORY_CHARS` 6000) + the message. Bounded retries
   of transient errors and **one repair request** when the output fails the schema
   ([LLM integration](../integrations/ai-coach-llm.md)).
5. **Output checks** (`app/domain/coach_output.py`): strict schema, known intent, operations
   only on workout ids present in the retrieved context and editable (not completed, past or
   the race), referenced workout ids filtered to the context. Anything else is a failed answer.
6. **Proposal:** for `plan_modification` with operations, a proposal is stored and validated by
   the Training Plan Service immediately; the answer carries it with its preview.
7. **Failure:** the user message is kept, an assistant message with `status: error` says the
   plan was not changed, and the API answers `503 llm_unavailable` / `502 llm_invalid_output`
   so the UI can offer **Retry** (same `client_message_id`).

## Intents

`general_question`, `training_explanation`, `workout_feedback`, `plan_modification`,
`clarification_required` (the coach asks which workout or date was meant instead of guessing),
`unsupported` (not about running: declined).

## Safety

- Medical: the prompt forbids diagnoses; pain or worrying symptoms → rest and a professional.
- Prompt injection: context, history and the message are data; the model's output is parsed,
  never executed; proposals cannot touch workouts outside the context; every change still goes
  through Training Plan Service validation and explicit user approval.
- Isolation: every query filters on the caller's `user_key`; other users' conversations,
  proposals and feedback answer `404`. Downstream calls relay the caller's own token, so other
  services enforce their own ownership as well.
- Secrets: the LLM key and `INTERNAL_COACH_TOKEN` come from the environment, are `SecretStr`,
  never logged; prompts and raw model responses are not stored or logged.

## Feedback

Post-run feedback (`/v1/feedback`) is attached to an activity of the caller (verified through
the Activity Service). It is included in the coach's context (last 5 entries) and **never changes
the plan automatically**: a "felt harder" note can lead the coach to *suggest* an easier session,
which again is only a proposal.

## Related

[Plan-change workflow](plan-change-workflow.md) · [API](../api/ai-coach-service.md) ·
[LLM integration](../integrations/ai-coach-llm.md) · [Testing](../development/ai-coach-testing.md) ·
[Training plan events](../events/training-plan-events.md)
