# LLM provider for plan generation

> **Status (2026-12-10): the real LLM integration was tested live** against Groq
> (`openai/gpt-oss-120b`, free "on_demand" tier) with the project owner's key, through the opt-in
> tests below. Results are in [Live verification](#live-verification-2026-12-10). All automated
> tests, CI and the integration stack still use the deterministic **mock provider**.

## Providers

| `LLM_PROVIDER` | What it is | Cost / network |
|---|---|---|
| `mock` (default) | `MockProvider`: a deterministic, rule-based planner in the service (Riegel-based paces blended with recent history, cut-back every 4th week, taper, long run on the preferred day, quality sessions apart). It returns the same JSON shape a model must return and goes through the same parsing and validation. Model name `runcloud-mock-planner-v1`. | Free, offline |
| `openai_compatible` | `OpenAICompatibleProvider`: `POST {LLM_BASE_URL}/chat/completions` with structured output. Default target: **Groq**, model `openai/gpt-oss-120b`. | Paid / rate-limited by the provider |

Plans are labelled with the provider and model that produced them (`generated_by`), in drafts,
plans and events, so a mock plan is never mistaken for an AI-generated one.

## Configuration

| Variable | Default | Notes |
|---|---|---|
| `LLM_PROVIDER` | `mock` | `mock` or `openai_compatible` |
| `LLM_BASE_URL` | `https://api.groq.com/openai/v1` | Must be `https` (http only with `APP_ENV=test`) |
| `LLM_MODEL` | `openai/gpt-oss-120b` | A model that supports strict JSON-schema output |
| `LLM_API_KEY` | – | **Required** for `openai_compatible`; the service refuses to start without it |
| `LLM_TIMEOUT_SECONDS` | `120` | Per request |
| `LLM_MAX_OUTPUT_TOKENS` | `12000` | Sent as `max_completion_tokens`. Groq counts it into its up-front token estimate (see below); 12000 fits plans up to about 9–10 weeks |
| `LLM_TEMPERATURE` | `0.2` | |
| `LLM_REASONING_EFFORT` | `low` | Sent as `reasoning_effort` (empty = not sent) |
| `LLM_STRICT_SCHEMA` | `true` | `response_format.json_schema.strict` |
| `LLM_MAX_CONCURRENT` | `2` | Global limit across workers (advisory lock) |

Local stack: put `LLM_PROVIDER=openai_compatible` and `LLM_API_KEY=…` in
`runcloud-infrastructure/.env` (git-ignored) and `make up`. **Never commit a key.** The key is a
`SecretStr`: it is not logged, not part of error messages and not part of `repr`.
`compose.test.yaml` forces `LLM_PROVIDER=mock` so integration tests never call a real model.

## Request (as documented by Groq's OpenAI-compatible API)

```json
{
  "model": "openai/gpt-oss-120b",
  "messages": [{"role": "system", "content": "…"}, {"role": "user", "content": "…"}],
  "response_format": {
    "type": "json_schema",
    "json_schema": {"name": "training_plan", "strict": true, "schema": { … }}
  },
  "max_completion_tokens": 12000,
  "temperature": 0.2,
  "reasoning_effort": "low",
  "stream": false
}
```

Header: `Authorization: Bearer <LLM_API_KEY>`. Per the provider documentation, strict mode
requires every property to be `required` and `additionalProperties: false` everywhere, and
streaming is not available with structured outputs. The schema (`PROPOSAL_JSON_SCHEMA` in
`app/domain/proposal.py`) is hand-written to satisfy that; a unit test checks it, and checks that
it matches the Pydantic model used to parse the answer. Numeric limits are **not** in the schema
(they are not reliably supported by strict mode); they are enforced by the validator.

## Output contract

The model returns `summary`, `warnings[]`, `weeks[]` (`number`, `focus`) and `workouts[]`
(`date`, `type`, `title`, `description`, `distance_km`, `duration_min`, `pace_fast_s_per_km`,
`pace_slow_s_per_km`, `intensity`, `segments[]`). Human-friendly units for the model; the service
converts to metres and seconds. Then the same validation as for every plan applies
([plan-generation.md](../development/plan-generation.md#validation)).

## Error handling

| Provider answer | Classification | Job outcome |
|---|---|---|
| 413 | `request_too_large` — also Groq's answer when one request's estimated tokens exceed the account's **tokens-per-minute** limit; the provider's explanation is kept in the job error | Failed immediately (waiting does not help) |
| 401 / 403 | `provider_auth` (configuration) | Failed immediately |
| 404 (model) | `provider_model` (configuration) | Failed immediately |
| 429, 498 (capacity) | `rate_limited`, `Retry-After` respected | `retry_pending`, backoff |
| 5xx, timeouts, connection errors | `provider_unavailable` / `provider_timeout` | `retry_pending`, backoff |
| 400 "does not match the expected schema", invalid JSON, schema mismatch | invalid output | Repair attempt with the errors |
| `finish_reason: "length"` | `output_truncated` | Failed immediately with advice (a repair with the same limit would be cut off again) |
| Valid JSON that breaks training rules | validation errors | Repair attempt; after `GENERATION_REPAIR_ATTEMPTS` → `plan_invalid` |

**Repair requests** resend the original prompt plus the list of problems found, **not** the
rejected answer. Resending the answer (the first design) doubled the request size and made
every repair exceed Groq's free-tier limit (observed live: `413`).

The attempt log of a job stores provider, model, duration, token usage and error/validation
codes — never prompts or responses.

## Privacy

Prompts contain only the training context: race distance/date/target, preferences, unavailable
date ranges, a summary of recent training (weekly volumes, longest run, average pace, inferred
experience) and the rules. No name, e-mail, user id, token or raw activity list is sent. A unit
test checks that prompts carry no identity.

## Live test (opt-in)

```bash
cd runcloud-training-service
# provider call + parsing + validation + repairs, for a fictional runner (LLM_LIVE_WEEKS, default 6)
RUNCLOUD_LLM_LIVE_TESTS=1 LLM_API_KEY=<your key> make test-llm-live
# the full worker path: generate request -> job -> real provider -> draft -> acceptance
RUNCLOUD_LLM_LIVE_TESTS=1 LLM_API_KEY=<your key> TEST_DATABASE_URL=<dev database> \
    uv run pytest -m llm_live -s tests/llm_live/test_llm_live_worker.py
```

Both print only counts, timings, token usage and validation codes, are skipped unless the
variables are set, and never run in CI. Keep the key outside the repositories.

## Live verification (2026-12-10)

Groq, `openai/gpt-oss-120b`, free tier (limits reported by the API: **8,000 tokens per minute**,
1,000 requests per minute). One call per minute to stay within the limit.

| Run | Result |
|---|---|
| 6-week 10K plan, first prompt version | Valid JSON matching the strict schema (3,589 prompt + 5,959 output tokens, 14 s), but runs on non-training days and back-to-back hard days; the repair request (which resent the answer) was rejected with `413` (over 8,000 TPM). Led to two fixes: explicit `run_dates` per week in the prompt (the model no longer has to work out weekdays) and compact repair requests. |
| 6-week plan, fixed prompt | **Valid on the first attempt**: 7 weeks, 24 runs, 108 km (2,135 + 6,191 tokens, 13.3 s). |
| Worker path, 8-week plan, `LLM_MAX_OUTPUT_TOKENS=32000` | `413`: "Limit 8000, Requested 8095" (Groq's up-front estimate includes the output allowance). |
| Worker path, 8-week plan, `LLM_MAX_OUTPUT_TOKENS=12000` | **Completed on the first call**: 9 weeks, 32 workouts, 212 km (2,167 + 5,361 tokens, 11.7 s), draft accepted, active plan labelled `openai_compatible` / `openai/gpt-oss-120b`. |
| 16-week plan, `LLM_MAX_OUTPUT_TOKENS=12000` | `413`: "Limit 8000, Requested 8366". |

**Limitation:** with Groq's free tier, plans of more than about 9–10 weeks cannot be generated by
this model (the job fails with `request_too_large` and Groq's explanation). A higher-limit tier,
or a model with a higher per-minute limit, removes this. The mock provider has no such limit.
