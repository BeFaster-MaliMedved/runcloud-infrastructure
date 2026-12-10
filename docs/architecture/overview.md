# Architecture overview

Status legend: **✅ implemented** (Milestones 1–3) · **🕓 planned** (later milestone, number in brackets).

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
        worker["training worker 🕓 [4]"]
    end

    subgraph external["External integrations"]
        entra["Microsoft Entra External ID ✅ code [2]"]
        garmin["Garmin Connect Personal API ✅ adapter [3]"]
        groq["Groq LLM API [4,5]"]
        func["Azure Functions daily sync [8]"]
    end

    browser -->|":3000 static site"| fe
    browser -->|":8000 /api/*"| kong
    kong --> us & as & ts & cs & ps
    us --> udb
    as --> adb
    aw --> adb
    ts --> tdb
    cs --> cdb
    ps --> pdb
    aw -->|activity.* events| kafka
    ts -. events 🕓 .-> kafka
    kafka -. consume 🕓 .-> ts & ps
    ps -. gRPC 🕓 [6] .-> as
    browser -->|OIDC PKCE| entra
    aw -->|Personal API| garmin
    ts -. plan generation 🕓 .-> groq
    cs -. proposals 🕓 .-> groq
    func -. trigger sync 🕓 .-> as
    ts --- worker
```

## What exists after Milestone 3

| Component | State | Notes |
|---|---|---|
| Frontend | ✅ | Landing page with live connectivity panel; MSAL sign-up/sign-in/sign-out (redirect, PKCE); protected routes; onboarding; settings (profile, preferences); availability with date pickers; app shell with placeholders for later areas |
| Kong | ✅ | Five prefix routes (`/api/users`, `/api/activities`, `/api/training`, `/api/coach`, `/api/progress`), CORS for local origins, `X-Request-ID` correlation, timeouts, 600 req/min per IP, 1 MB body limit, `/api/*/internal` blocked (404); Admin API bound to container loopback; forwards bearer tokens (does not validate them) |
| Five FastAPI services | ✅ | `/`, `/health/live`, `/health/ready` (PostgreSQL check), `/docs`; config validation at startup; consistent JSON errors; request ID propagation; independent Dockerfile, tests, CI |
| PostgreSQL | ✅ | One server, five databases, five least-privilege roles; cross-database connections denied |
| Alembic | ✅ | Per service; initial migration `0001` creates `schema_info` in the service's own database |
| Kafka | ✅ | Single KRaft broker, four RunCloud topics (3 partitions, RF 1), auto-creation disabled |
| Contracts | ✅ | `runcloud-contracts`: event envelope (Pydantic + JSON Schema), topic names, header names |
| Authentication (Entra External ID) | ✅ code · ⚠️ tenant manual | Every service validates access tokens with `runcloud_auth` and has `GET /v1/auth/whoami`; the tenant/app registrations are a manual step ([setup](../authentication/entra-external-id-setup.md), [design](../authentication/overview.md)) |
| User Service | ✅ | `user_db`: users (`tid`+`oid` identity), runner preferences, unavailability periods; `/v1/me`, `/v1/me/preferences`, `/v1/me/unavailability`; idempotent concurrent-safe provisioning |
| Activity Service | ✅ (Garmin adapter verified live 2026-12-10) | `activity_db`: Garmin/demo connection (encrypted credentials), durable sync jobs, normalized running activities with deduplication, transactional outbox; worker container; manual entries; `activity.*` events on Kafka ([architecture](activity-service.md), [API](../api/activity-service.md), [events](../events/activity-events.md), [Garmin](../integrations/garmin-api-research.md)) |
| Business events, outbox | ✅ M3 (activity) · 🕓 M4–M6 (others) | Outbox + at-least-once publishing in the Activity Service; consumers come with training/progress |
| gRPC (progress → activity), GraphQL (progress) | 🕓 M6 | Activity gRPC **contract** defined in M3 (`contracts/proto/runcloud/activity/v1`) |
| Training worker, LLM integration | 🕓 M4–M5 | |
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
| REST (internal) | Synchronous service-to-service calls (e.g. training → user for availability) | M4–M5 |
| Kafka | Domain events with the common envelope, transactional outbox, idempotent consumers | ✅ M3 producer (activity) · M4–M6 consumers |
| Internal trigger | Scheduler → `POST /internal/v1/sync/scheduled` (shared token, blocked at Kong) | ✅ M3 (`make trigger-sync`); Azure Function in M8 |
| gRPC | Progress Service → Activity Service (normalized activities) | M6 |
| GraphQL | Frontend → Progress Service statistics | M6 |

## Request IDs

Kong's `correlation-id` plugin sets `X-Request-ID` (or keeps a valid incoming one). Every service
echoes it in responses and includes it in error bodies. Events will copy it to
`EventEnvelope.correlation_id`, so a request can be traced across services and topics.

## Availability

The local stack runs one PostgreSQL instance and one Kafka broker with replication factor 1.
**Neither is highly available**: losing the container or its volume loses availability (and,
for the volume, data). This is acceptable for development; production considerations are
documented with the Azure deployment (Milestone 8).
