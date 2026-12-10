# Testing the AI Coach

No routine test calls a paid LLM: unit, service and stack tests use the deterministic mock coach
or a scripted test provider. The real model is only used by the opt-in live test.

## Levels

| Level | Where / command | What it covers |
|---|---|---|
| Unit (coach) | `runcloud-coach-service`: `make test` | Output schema is in the strict subset (no `anyOf`, all properties required); parsing and consistency checks; operation conversion and id checks; prompt construction (context as data, history bounds, repair request); the mock coach (dates and weekdays, "can't run", move, easier, switch, reduce, travel, missed workout, clarification, never touching locked workouts); context heuristic and time zones; the OpenAI-compatible adapter with simulated HTTP responses (request body carries the schema; 429/503 transient, 401/413 not; account ids stripped from messages; key never in `repr`); configuration validation |
| Service (coach, PostgreSQL) | `TEST_DATABASE_URL=… make test` | 31 tests against a real database with fake User/Activity/Training services (`tests/support.py`) and a scripted provider: conversations (lifecycle, order, archive, delete, isolation), answers from the actual plan / race / recent runs / missing data, unavailable sources, user-scoped context, prompts never stored, proposals (validated but nothing changed, clarification, time zones), one repair then failure without changes, bounded retries, configuration errors not retried, idempotent resend and retry after failure, rate limit and token budget, accept once / duplicate / **concurrent** accept, reject, **stale** after a manual edit, **lost apply response**, training service down at acceptance and at validation, invalid/expired proposals, isolation, status constraints in the database, feedback CRUD/validation/outage and its use as context |
| Service (training, PostgreSQL) | `runcloud-training-service`: `TEST_DATABASE_URL=… make test` | `tests/integration/test_proposals.py` (20 tests): preview saves nothing, single and multi-workout changes, replace with rest, remove, invalid dates, conflicts, completed/race/unknown workouts, pace and volume rules escalated for AI, replace must be easier, strict schema, stale version, internal auth (secret **and** user; off without a secret), one event and one version per apply, idempotency, **concurrent duplicate apply** (applied once), manual edit makes it stale, invalid not applied, restore after an applied proposal. Unit: an applied proposal replays as one version |
| Frontend | `runcloud-frontend`: `npm test` | `src/pages/CoachPages.test.tsx` against a fake coach backend (`src/test/coachBackend.ts`): new conversation, thinking state, answer, context chips, workout links; switching conversations; unavailable coach with **Retry using the same `client_message_id`**; proposal preview (before/after, warnings, base version) with no apply before acceptance; accept → applied with links to the plan and version history; reject; stale proposal → explanation and "Ask again"; feedback form on the activity page |
| Stack (Docker Compose, mock coach) | `runcloud-infrastructure`: `make test-integration` | `tests/integration/test_coach.py`: through Kong with real services, PostgreSQL and Kafka — the coach answers from the real plan; a change request becomes a proposal validated by the real Training Plan Service; **nothing changes before approval**; accept → new plan version, duplicate accept returns the same version, history shows "AI Coach proposal applied", `plan.proposal_applied` consumed from Kafka and validated against the envelope; a manual edit makes the next proposal stale (`409 proposal_stale`, plan unchanged); reject changes nothing; restore undoes the AI change; history order. Feedback ownership and validation, other users' resources `404`, `/api/*/internal` blocked at Kong, coach tables exist only in `coach_db` |
| Live LLM (opt-in) | `runcloud-coach-service`: `RUNCLOUD_LLM_LIVE_TESTS=1 COACH_LLM_API_KEY=… make test-llm-live` | Three messages through the real adapter, prompt, schema, checks and repair ([LLM integration](../integrations/ai-coach-llm.md#live-test-opt-in)). Skipped unless both variables are set; costs tokens. Passed 3/3 against Groq on 2026-12-10 |

## Running locally

```bash
# Unit tests only (no database needed)
cd runcloud-coach-service && make test
cd runcloud-training-service && make test

# With PostgreSQL: start the stack's database (make up-dev in runcloud-infrastructure), then
TEST_DATABASE_URL=postgresql+psycopg://coach_app:<password from .env>@localhost:5432/coach_db make test

# Frontend
cd runcloud-frontend && npm test

# Everything through the gateway (builds images, mock coach forced by compose.test.yaml)
cd runcloud-infrastructure && make test-integration
```

`compose.test.yaml` sets `COACH_LLM_PROVIDER=mock` and raises `COACH_MESSAGES_PER_MINUTE` so the
stack tests are deterministic and never call a model, whatever `.env` contains.

## Manual check (local stack)

1. `make up`, sign in, have an active plan (Training Plan page).
2. **AI Coach** → "What is my training plan for this week?" — the answer lists the real
   workouts; context chips show the race, week and plan version.
3. "I can't run on Wednesday." — a proposal card with before/after; the plan is unchanged.
4. Accept → "Applied", plan version +1; **History** shows "AI Coach proposal applied (…),
   approved by you"; restore the previous version to undo.
5. Ask for another change, edit the plan manually, then accept the proposal → "Out of date" and
   "Ask again with my current plan".
6. Activities → a run → **How did it feel?** → save; ask the coach about that run.
