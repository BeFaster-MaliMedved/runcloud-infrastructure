# Architecture overview

Status legend: **✅ implemented** (Milestones 1–5) · **🕓 planned** (later milestone, number in brackets).

## Component diagram

```mermaid
flowchart LR
    browser([Browser])

    subgraph local["Docker Compose network (runcloud)"]
        fe["Frontend ✅<br/>React · nginx :8080"]
        kong["Kong gateway ✅<br/>DB-less · :8000"]

        subgraph services["FastAPI microservices ✅"]
            us["user-service"]
            as["activity-service"]
            ts["training-service"]
            cs["coach-service"]
            ps["progress-service"]
        end

        subgraph pg["PostgreSQL 17 ✅ (one server)"]
            udb[(user_db)]
            adb[(activity_db)]
            tdb[(training_db)]
            cdb[(coach_db)]
            pdb[(progress_db)]
        end

        kafka{{"Kafka 4.3 KRaft ✅<br/>runcloud.activities · .training-plans<br/>.workouts · .sync"}}
        aw["activity-worker ✅<br/>sync jobs · outbox publisher"]
        worker["training-worker ✅<br/>generation jobs · activity consumer<br/>outbox publisher"]
        pw["progress-worker ✅<br/>analytics consumer"]
    end

    subgraph external["External integrations"]
        entra["Microsoft Entra External ID ✅ code [2]"]
        garmin["Garmin Connect Personal API ✅ adapter [3]"]
        groq["LLM API (OpenAI-compatible, Groq)<br/>plans ✅ verified live [4] · coach ✅ verified live [5]"]
        func["Azure Functions daily sync [8]"]
    end

    browser -->|":3000 static site"| fe
    browser -->|":8000 /api/*"| kong
    kong --> us & as & ts & cs & ps
    us --> udb
    as --> adb
    aw --> adb
    ts --> tdb
    worker --> tdb
    ts -->|token relay REST| us & as
    cs --> cdb
    cs -->|"context: token relay REST"| us & as & ts
    cs -->|"proposals: /internal/v1 validate · apply<br/>(token relay + shared secret)"| ts
    ps --> pdb
    aw -->|activity.* events| kafka
    worker -->|"plan.* / workout.* events<br/>(incl. plan.proposal_applied)"| kafka
    kafka -->|activity.* consumed| worker
    kafka -->|"activity.* · plan.* · workout.*"| pw
    pw --> pdb
    ps -->|"gRPC :50051 (rebuild / verify)"| as
    ps -->|"plan snapshots /internal/v1/progress<br/>(rebuild; shared secret)"| ts
    browser -->|OIDC PKCE| entra
    aw -->|Personal API| garmin
    worker -. plan generation (opt-in; mock by default) .-> groq
    cs -. "coach answers (opt-in; mock by default)" .-> groq
    func -. trigger sync 🕓 .-> as
```

## What exists after Milestone 6

| Component | State | Notes |
|---|---|---|
| Frontend | ✅ | AI Coach chat (conversation list, history, context chips, proposal cards with before/after, accept/reject, stale handling, links to plan and history), post-run feedback on activity pages; landing page with live connectivity panel; training plan (race goal, generation progress, draft preview/accept, week/month calendar, workout editing with dry-run warnings, history/compare/restore, match suggestions); MSAL sign-up/sign-in/sign-out (redirect, PKCE); protected routes; onboarding; settings (profile, preferences); availability with date pickers; **Progress dashboard** (overview cards, weekly distance, pace trend, planned vs actual, adherence, recent runs, 4w/8w/3m/custom ranges, freshness banner; GraphQL via graphql-request, charts via recharts) |
| Kong | ✅ | Five prefix routes (`/api/users`, `/api/activities`, `/api/training`, `/api/coach`, `/api/progress`), CORS for local origins, `X-Request-ID` correlation, timeouts, 600 req/min per IP, 1 MB body limit, `/api/*/internal` blocked (404); Admin API bound to container loopback; forwards bearer tokens (does not validate them) |
| Five FastAPI services | ✅ | `/`, `/health/live`, `/health/ready` (PostgreSQL check), `/docs`; config validation at startup; consistent JSON errors; request ID propagation; independent Dockerfile, tests, CI |
| PostgreSQL | ✅ | One server, five databases, five least-privilege roles; cross-database connections denied |
| Alembic | ✅ | Per service; initial migration `0001` creates `schema_info` in the service's own database |
| Kafka | ✅ | Single KRaft broker, four RunCloud topics (3 partitions, RF 1), auto-creation disabled |
| Contracts | ✅ | `runcloud-contracts`: event envelope (Pydantic + JSON Schema), topic names, header names |
| Authentication (Entra External ID) | ✅ code · ⚠️ tenant manual | Every service validates access tokens with `runcloud_auth` and has `GET /v1/auth/whoami`; the tenant/app registrations are a manual step ([setup](../authentication/entra-external-id-setup.md), [design](../authentication/overview.md)) |
| User Service | ✅ | `user_db`: users (`tid`+`oid` identity), runner preferences, unavailability periods; `/v1/me`, `/v1/me/preferences`, `/v1/me/unavailability`; idempotent concurrent-safe provisioning |
| Activity Service | ✅ (Garmin adapter verified live 2026-12-10) | `activity_db`: Garmin/demo connection (encrypted credentials), durable sync jobs, normalized running activities with deduplication, transactional outbox; worker container; manual entries; `activity.*` events on Kafka ([architecture](activity-service.md), [API](../api/activity-service.md), [events](../events/activity-events.md), [Garmin](../integrations/garmin-api-research.md)) |
| Training Plan Service | ✅ (mock provider by default; Groq verified live 2026-12-10, free tier limits plans to ~9–10 weeks) | `training_db`: race goals, asynchronous generation jobs with leases/retries/repair, drafts, **event-sourced plans** (append-only `plan_events`) with synchronous CQRS projections and rebuild, calendar, workout editing with dry-run validation, version history/compare/restore, deterministic activity matching from Kafka; `training-worker` container ([architecture](training-plan-service.md), [ES/CQRS](event-sourcing-cqrs.md), [API](../api/training-plan-service.md), [events](../events/training-plan-events.md), [LLM](../integrations/llm-provider.md)) |
| Business events, outbox | ✅ M3 (activity) · ✅ M4 (training) · ✅ M6 (progress consumer) | Outbox + at-least-once publishing in Activity and Training services (M6 fixed a delivery-report bug that republished every event); the Training Plan Service consumes `runcloud.activities`, the Progress Service all three topics, idempotently ([progress consumers](../events/progress-consumers.md)) |
| gRPC (progress → activity), GraphQL (progress) | ✅ M6 | Activity Service serves `runcloud.activity.v1.ActivityService` on :50051 (per-caller secret, delegated token or purpose-bound grant; [API](../api/activity-grpc.md)); Progress Service GraphQL at `/api/progress/graphql` ([API](../api/progress-graphql.md)) |
| Progress Service | ✅ M6 | `progress_db`: activity/plan/workout projections, weekly/monthly aggregates, idempotent ordered consumer with dead letters, freshness, rebuild/verify CLI from the source services ([architecture](progress-service.md), [formulas](analytics-projections.md), [rebuild](../development/analytics-rebuild.md)) |
| AI Coach Service | ✅ M5 (mock coach by default; Groq verified live 2026-12-10 via the opt-in test) | `coach_db`: conversations, messages (no prompts stored), workout feedback, plan-change proposals with a state machine; context from User/Activity/Training APIs (token relay, bounded windows, independent failure per source); strict JSON output, one repair, bounded retries, rate limit and daily token budget; proposals validated and applied **only** by the Training Plan Service after explicit approval (idempotent per proposal, stale detection, `plan.proposal_applied`, undo via restore) ([architecture](ai-coach-service.md), [workflow](plan-change-workflow.md), [API](../api/ai-coach-service.md), [LLM](../integrations/ai-coach-llm.md), [testing](../development/ai-coach-testing.md)) |
| AKS, Helm, Terraform, ACR, CD | 🕓 M8 | |
| Prometheus, Grafana, Loki | 🕓 M9 | |

## Service responsibilities and data ownership

| Service | Owns (database) | Gateway prefix |
|---|---|---|
| User Service | Profiles linked to Entra identities, preferences, training days, long-run day, unavailability (`user_db`) | `/api/users` |
| Activity Service | Garmin connections, synchronization, activities, deduplication (`activity_db`) | `/api/activities` |
| Training Plan Service | Race goals, plans, workout calendar, plan versions (event sourcing, CQRS), change validation (`training_db`) | `/api/training` |
| AI Coach Service | Conversations, feedback, structured change proposals (`coach_db`) | `/api/coach` |
| Progress Service | Statistics and analytics projections (`progress_db`) | `/api/progress` |

Rules enforced from the start:

1. **Database per service.** Each service receives only its own connection string. Its role
   (`<service>_app`) owns its database and has no other privileges; `CONNECT` is revoked from
   `PUBLIC` on every database, so a role cannot even connect to another service's database
   (verified by `tests/integration/test_databases.py`).
2. **No shared persistence code.** Only contracts (event envelope, topic names, header names) are
   shared, as a versioned package. No service imports another service's code.
3. **The frontend talks only to Kong.** Services are reachable from the host only via the gateway
   (or explicitly through `compose.dev.yaml` for debugging).

## Communication (target architecture)

| Mechanism | Used for | Milestone |
|---|---|---|
| REST via Kong | Frontend → services | ✅ routing; endpoints from M2 |
| REST (internal) | Synchronous service-to-service calls: training → user (preferences, unavailability) and → activity (recent runs), relaying the caller's token | ✅ M4 |
| REST (internal, versioned) | coach → user/activity/training (context, token relay); coach → training `/internal/v1/proposals` (validate, apply, status; token relay + `X-Internal-Token`) | ✅ M5 |
| Kafka | Domain events with the common envelope, transactional outbox, idempotent consumers | ✅ M3 producer (activity) · ✅ M4 producer + consumer (training) · ✅ M6 consumer (progress) |
| Internal trigger | Scheduler → `POST /internal/v1/sync/scheduled` (shared token, blocked at Kong) | ✅ M3 (`make trigger-sync`); Azure Function in M8 |
| gRPC | Progress Service → Activity Service (normalized activities) | ✅ M6 |
| GraphQL | Frontend → Progress Service statistics | ✅ M6 |

## Request IDs

Kong's `correlation-id` plugin sets `X-Request-ID` (or keeps a valid incoming one). Every service
echoes it in responses and includes it in error bodies. Events will copy it to
`EventEnvelope.correlation_id`, so a request can be traced across services and topics.

## Availability

The local stack runs one PostgreSQL instance and one Kafka broker with replication factor 1.
**Neither is highly available**: losing the container or its volume loses availability (and,
for the volume, data). This is acceptable for development; production considerations are
documented with the Azure deployment (Milestone 8).
