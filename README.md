# RunCloud – AI Running Coach

RunCloud is a cloud-native web application that builds personalised running training plans from
a runner's history, race goals and availability, and offers an AI coach that can propose plan
changes for the runner to approve. It is a Cloud Computing course project (Group 30).

**This repository (`runcloud-infrastructure`) is the entry point of the project:** it holds the
local Docker Compose stack, Kong gateway configuration, PostgreSQL and Kafka setup, the shared
contracts package, cross-service integration tests and project documentation.

> **Status: Milestone 6 – Progress analytics.** The Progress Service consumes activity, plan and
> workout events from Kafka into its own projections (`progress_db`) and serves weekly/monthly
> volume, distance-weighted pace, running frequency, training adherence and planned-versus-actual
> comparisons through **GraphQL** (`/api/progress/graphql`). It rebuilds and verifies its
> projections from the Activity Service over **gRPC** and from Training Plan Service snapshots.
> The **Progress** page shows the dashboard and how fresh the analytics are
> ([Progress Service](docs/architecture/progress-service.md)).
>
> **Milestone 5 – AI Coach.** Runners chat with an AI coach that answers from their real
> plan, recent runs and post-run feedback (context retrieved through the other services' APIs,
> never their databases). Change requests such as "I can't run on Wednesday" become **structured
> proposals** that the Training Plan Service validates; the runner sees a before/after preview and
> the plan changes **only after explicit acceptance** — idempotently, as one event-sourced version
> (`plan.proposal_applied`) that restore can undo, and never over a plan that changed meanwhile
> (stale detection). The coach uses a deterministic **mock model** by default; with Groq
> (`openai/gpt-oss-120b`) it was **verified live** on 2026-12-10 through the opt-in test (free
> tier: about 3 messages per minute) ([AI coach LLM](docs/integrations/ai-coach-llm.md)).
>
> **Milestone 4 – training plans.** The Training Plan Service turns a race goal, the
> runner's preferences, availability and recent runs into a training plan: generated
> asynchronously by a worker, validated against training-load rules, previewed as a draft and
> activated only when the runner accepts it. Plans are **event-sourced** (append-only event store,
> CQRS projections that can be rebuilt), with a calendar, workout editing with dry-run validation,
> version history, comparison and restore. Completed runs arriving from the Activity Service on
> Kafka are matched to planned workouts. Plan generation uses a deterministic **mock provider** by
> default; the OpenAI-compatible adapter was **verified live against Groq** (`openai/gpt-oss-120b`,
> 2026-12-10; on Groq's free tier plans are limited to about 9–10 weeks)
> ([LLM provider](docs/integrations/llm-provider.md)).
> Milestone 3 (Garmin/demo activity import) was verified against the live Garmin Personal API.
> Milestone 2 (Entra External ID sign-in) still needs its one-time manual tenant setup:
> [Entra External ID setup](docs/authentication/entra-external-id-setup.md). Implemented versus
> planned: [architecture overview](docs/architecture/overview.md).

## 1. Technology stack

| Area | Technology |
|---|---|
| Frontend | React 19, TypeScript, Vite, Tailwind CSS 4 |
| Backend | Python 3.12, FastAPI, Uvicorn, Pydantic v2, SQLAlchemy 2, Alembic, psycopg 3 |
| Data | PostgreSQL 17 (one server, five isolated databases) |
| Messaging | Apache Kafka 4.3 (KRaft mode, single broker) |
| Gateway | Kong 3.9 (DB-less, declarative) |
| Identity | Microsoft Entra External ID (MSAL React, PKCE); JWT validation with PyJWT (`runcloud_auth`) |
| Tooling | Docker Compose, uv, Ruff, pytest, ESLint, Vitest, GitHub Actions |
| Integrations | Garmin Connect Personal API (httpx), Fernet credential encryption (`cryptography`), Kafka producer (`confluent-kafka`) |
| Later milestones | Groq LLM API, AKS, Helm, Terraform, Prometheus/Grafana/Loki |

## 2. Repository structure

RunCloud uses **seven independent Git repositories**, cloned side by side into one workspace:

```
RunCloud/
├── runcloud-user-service/        FastAPI · user_db      · /api/users
├── runcloud-activity-service/    FastAPI · activity_db  · /api/activities
├── runcloud-training-service/    FastAPI · training_db  · /api/training
├── runcloud-coach-service/       FastAPI · coach_db     · /api/coach
├── runcloud-progress-service/    FastAPI · progress_db  · /api/progress
├── runcloud-frontend/            React + Vite + Tailwind
└── runcloud-infrastructure/      ← this repository
```

This repository:

```
runcloud-infrastructure/
├── compose.yaml            # full local stack
├── compose.dev.yaml        # optional: host ports for debugging (127.0.0.1 only)
├── compose.test.yaml       # integration tests: test-only identity provider + test runner
├── compose.devauth.yaml    # development sign-in in the browser (on top of compose.test.yaml)
├── .env.example            # all local settings (development placeholders)
├── Makefile                # developer commands (make help)
├── kong/kong.yml           # gateway routes, CORS, request IDs, rate/size limits, internal-route block
├── postgres/init/          # creates the five databases and roles
├── kafka/                  # topic list and creation script
├── contracts/              # runcloud-contracts package: event envelope, topics, headers; proto/ (gRPC contracts)
├── auth/                   # runcloud-auth package: token validation (vendored into each service)
├── tests/integration/      # cross-service tests (databases, gateway, Kafka, auth, users, activities)
├── tests/test_idp/         # TEST-ONLY OpenID Connect provider for the integration tests
├── scripts/                # clone / status / test-all / sync-auth helpers
├── docs/                   # architecture, authentication, development and API docs
└── .github/workflows/      # CI: lint, contract tests, full-stack integration test
```

Each service repository has the same layout (`app/{api,core,db,domain,services}`, `alembic/`,
`tests/`, `Dockerfile`, `pyproject.toml` + `uv.lock`, CI workflow); see each repository's README.

**How this differs from the milestone's suggested monorepo layout:** the master specification
requires separate repositories, so `frontend/` → `runcloud-frontend`, `services/*` → the five
service repositories, and `infrastructure/`, `packages/contracts`, `tests/integration`, `docs/`,
`scripts/`, `compose.yaml` and `Makefile` → this repository.

## 3. Prerequisites

- Linux (or macOS/WSL2) with **Docker Engine ≥ 24 and Docker Compose v2**
- **Git**
- For running repository checks outside Docker: **[uv](https://docs.astral.sh/uv/)** (installs
  Python 3.12 itself) and **Node.js ≥ 22.12** with npm
- ~4 GB free RAM for the full stack

Ubuntu: `sudo apt install docker.io docker-compose-v2 nodejs npm pipx && pipx install uv`, then
add yourself to the `docker` group (`sudo usermod -aG docker $USER`, log out and in).

## 4. Local environment setup

```bash
mkdir RunCloud && cd RunCloud
git clone https://github.com/BeFaster-MaliMedved/runcloud-infrastructure.git
cd runcloud-infrastructure
make clone          # clones the other six repositories next to this one
make env            # cp .env.example .env  (development-only values)
```

Sign-in works only once the Entra External ID tenant is set up and its public identifiers are in
`.env` (`AUTH_*`, `ENTRA_*`): follow
[docs/authentication/entra-external-id-setup.md](docs/authentication/entra-external-id-setup.md).
Until then the stack still starts: the frontend shows *sign-in not configured* and authenticated
API calls answer `503`.

**Without a tenant**, use development sign-in to try the app in the browser:

```bash
make up-devauth     # test identity provider + services in APP_ENV=test + dev sign-in page
make up             # back to the normal (Entra) configuration
```

*Sign in* then asks only for a username. The same username always opens the same profile, and a
red banner marks the mode. It is for local use only: see
[authentication design](docs/authentication/overview.md#development-sign-in-mode).

## 5. Start and stop

```bash
docker compose up --build -d     # or: make up      — build and start everything
docker compose ps                # or: make ps      — all services should become "healthy"
docker compose logs -f kong      # or: make logs S=kong
docker compose down              # or: make down    — stop, KEEPING data
```

Deliberate reset (deletes all PostgreSQL and Kafka data; databases are re-created on next start):

```bash
docker compose --profile test down -v --remove-orphans     # or: make reset
```

Debugging mode with host ports (PostgreSQL `127.0.0.1:5432`, Kafka `127.0.0.1:9094`,
services `127.0.0.1:8101–8105`): `make up-dev`.

## 6. Access

| What | URL |
|---|---|
| Frontend | http://localhost:3000 |
| API gateway (Kong) | http://localhost:8000 |
| Service via gateway | http://localhost:8000/api/users/ (users, activities, training, coach, progress) |
| Health | http://localhost:8000/api/users/health/live · `/health/ready` |
| OpenAPI docs | http://localhost:8000/api/users/docs (same pattern for every service) |
| User API (authenticated) | http://localhost:8000/api/users/v1/me (`/preferences`, `/unavailability`) |
| Activity API (authenticated) | http://localhost:8000/api/activities/v1/activities (`/connection`, `/sync`): [API reference](docs/api/activity-service.md) |
| Training API (authenticated) | http://localhost:8000/api/training/v1/races, `/v1/plans/...`: [API reference](docs/api/training-plan-service.md) |

PostgreSQL, Kafka, the services' own ports and the Kong Admin API are **not** published by default.
Gateway conventions: [docs/api/gateway.md](docs/api/gateway.md).

### Activities: Garmin or demo data

Sign in, open **Garmin** and either paste your own Garmin **Personal API key** or choose a **demo
scenario**. The `activity-worker` container runs the synchronization; **Activities** lists the
runs, and **Add run manually** records one by hand. Without a Garmin account, demo data
demonstrates the full flow (connect → sync → history → Kafka events). Details:
[Garmin setup](docs/integrations/garmin-setup.md).

```bash
make trigger-sync            # queue scheduled (incremental) syncs, like the future Azure timer
make logs S=activity-worker  # watch synchronization and outbox publishing
docker compose exec kafka /opt/kafka/bin/kafka-console-consumer.sh \
    --bootstrap-server localhost:9092 --topic runcloud.activities --from-beginning
```

### Training plans

Sign in, set your training days in **Settings**, open **Training Plan**, set a race goal and
generate a plan. The `training-worker` container generates it (mock provider unless you configure
an LLM key in `.env`, see [LLM provider](docs/integrations/llm-provider.md)); preview the draft,
accept it, then use the calendar to edit, move or complete workouts and **History** to compare or
restore versions. Runs synced from Garmin/demo data are matched to planned workouts automatically
or offered as suggestions.

```bash
make logs S=training-worker   # generation jobs, activity matching, outbox publishing
make verify-projections       # read model == replay of the event store?
make rebuild-projections      # rebuild the read model from the event store
```

### AI Coach

Open **AI Coach**, start a conversation and ask about your plan ("What is my training plan for
this week?", "Was my last run faster than planned?") or for a change ("I can't run on
Wednesday."). A change arrives as a proposal card with the before/after schedule and any
warnings; nothing changes until you press **Accept change** (then see **History**, where restore
undoes it). Give post-run feedback on an activity's page (**How did it feel?**); the coach uses
it as context. The coach answers with the mock model unless `COACH_LLM_PROVIDER` and
`COACH_LLM_API_KEY` are set in `.env` ([AI coach LLM](docs/integrations/ai-coach-llm.md)).

### Progress

Open **Progress** for this week's distance, runs, pace and plan adherence, weekly distance and
pace charts, planned vs actual per week and your recent runs (last 4 / 8 weeks, 3 months or a
custom range). New runs appear within seconds; the banner shows when analytics were last updated.
Operators: `make progress-status`, `make progress-rebuild [USER_KEY=…]`,
`make progress-verify USER_KEY=…` ([analytics rebuild](docs/development/analytics-rebuild.md)).

## 7. Migrations

Each service owns its Alembic migrations, in its own repository. In Docker Compose, every service
container runs `alembic upgrade head` against its own database at startup (`RUN_MIGRATIONS=true`).

```bash
make migrate          # apply migrations in all running service containers
make migrate-status   # current revision per service
# one service, from its own repository (needs DATABASE_URL, e.g. via make up-dev):
cd ../runcloud-user-service && make migrate
```

## 8. Tests

| Command (in this repository) | What it runs |
|---|---|
| `make test-integration` | Starts the stack with `compose.test.yaml` (adds a **test-only** identity provider and switches the services to `APP_ENV=test`), then runs cross-service tests on the Compose network and restores the normal configuration. Covers: database isolation (20 negative cross-access cases), Kong routing, CORS, request IDs, rate-limit headers, the 413 body limit, blocked internal routes, Admin API not exposed, Kafka; token validation in all five services (missing, expired, tampered, wrong scope, app-only); User Service onboarding, persistence, isolation and validation; Activity Service end to end (demo connection → worker sync → activities, events consumed from Kafka and validated against the envelope schema, manual entries, user isolation, internal trigger blocked at Kong but working inside the network with the service token); Training Plan Service end to end (race goal → worker generation with the mock provider → draft → acceptance → calendar → edit with version conflict → restore → `plan.*`/`workout.*` events on Kafka validated against the envelope → an activity event published to Kafka matched by the worker, duplicate ignored; append-only event store; isolation); Progress end to end (manual runs → Kafka → progress-worker → GraphQL weekly/monthly totals and pace, edit/delete reflected, isolation; generated plan → adherence and planned vs actual, matched run counted once; Activity gRPC API with the Progress Service's credentials: pagination, range, summary, authentication, delegated vs. grant access), followed by a verified rebuild of every user's analytics; AI Coach end to end with the mock coach (answer from the real plan → proposal validated by the Training Plan Service → nothing changed before acceptance → accept once, duplicate accept idempotent → `plan.proposal_applied` on Kafka → stale proposal after a manual edit → reject → undo via restore; feedback ownership; coach tables only in `coach_db`) |
| `make test-auth` | Unit tests of the shared `runcloud_auth` package (validation, key rotation, IdP outage) |
| `make check-auth` / `make sync-auth` | Check / update the vendored `runcloud_auth` copy in each service |
| `make test-contracts` | Unit tests of the shared contracts and auth packages |
| `make lint` | Ruff on this repository |
| `make test-repos` | Every repository built and tested **independently** (lint, tests, Docker build) |
| `make status` | Branch/commit/changes of each of the seven repositories |

Per repository: `make test` (services, unit tests; database tests when `TEST_DATABASE_URL` is set)
and `npm test` (frontend, MSAL mocked). No automated test needs Garmin, an LLM API, Azure or a
Microsoft account (plan generation and the coach use mock providers); live Entra sign-in is a manual check (setup guide, step 7). The live Garmin
test is opt-in with your own key ([Garmin setup](docs/integrations/garmin-setup.md#4-testing)); so is the live
LLM tests ([plan generation](docs/integrations/llm-provider.md#live-test-opt-in),
[AI coach](docs/integrations/ai-coach-llm.md#live-test-opt-in)).

## 9. Troubleshooting

| Problem | Fix |
|---|---|
| `required variable ... is missing a value` | Run `make env` (creates `.env` from `.env.example`) |
| `permission denied ... docker.sock` | Add yourself to the `docker` group and log in again |
| Port 8000 or 3000 already in use | Change `KONG_PROXY_PORT` / `FRONTEND_PORT` in `.env` (then also `PUBLIC_API_BASE_URL`) |
| A service stays `unhealthy` | `make logs S=<service>`: usually invalid configuration (the service lists the variable) or PostgreSQL not ready |
| `password authentication failed` after changing `.env` passwords | Init scripts run only on an empty volume: run `make db-init` (updates passwords) or `make reset` |
| `build path ../runcloud-... does not exist` | Clone the sibling repositories: `make clone` (or set `RUNCLOUD_WORKSPACE`) |
| Frontend shows *Unreachable* | Is Kong up (`make ps`)? Is the page opened on an origin allowed by CORS (localhost:3000 / 5173)? |
| Changed `kong/kong.yml` has no effect | `make gateway-reload` (Kong reads the file only at start/reload) |
| Sign-in/API errors with Entra (`AADSTS…`, 401, 403, 503) | See the troubleshooting table in the [Entra setup guide](docs/authentication/entra-external-id-setup.md#troubleshooting) |
| Plan generation stays *Waiting for a worker* | Is `training-worker` healthy (`make ps`)? `make logs S=training-worker` |
| Plan generation fails with `provider_auth` / `provider_model` | Wrong `LLM_API_KEY` / `LLM_MODEL` in `.env`; or set `LLM_PROVIDER=mock` |
| `context_invalid` when generating | Set training days (and a long-run day that is one of them) in Settings; check unavailable periods |
| Sync stays *Queued* | Is `activity-worker` healthy (`make ps`)? `make logs S=activity-worker` |
| Garmin: *Reconnection required* | The Personal API key expired or was deleted: create a new one in Garmin Connect and connect again |
| `ACTIVITY_CREDENTIALS_ENCRYPTION_KEYS` / `INTERNAL_SERVICE_TOKEN` missing | Older `.env`: copy these lines from `.env.example` (or generate your own values, see the comments there) |
| Kafka unhealthy after an unclean shutdown | `docker compose restart kafka`; if it persists, `make reset` (deletes local data) |

More detail: [local development guide](docs/development/local-setup.md).

## Documentation

- [Architecture overview](docs/architecture/overview.md): components, data ownership, implemented vs planned
- [Local development guide](docs/development/local-setup.md): configuration, databases, Kafka, testing
- [API gateway conventions](docs/api/gateway.md): routing, health and error formats, CORS
- [Activity Service architecture](docs/architecture/activity-service.md): sync jobs, outbox, normalization, security
- [Activity Service API](docs/api/activity-service.md) · [Activity events](docs/events/activity-events.md)
- [Training Plan Service architecture](docs/architecture/training-plan-service.md) · [Event sourcing and CQRS](docs/architecture/event-sourcing-cqrs.md)
- [Training Plan Service API](docs/api/training-plan-service.md) · [Training plan events](docs/events/training-plan-events.md)
- [LLM provider](docs/integrations/llm-provider.md) · [Plan generation rules](docs/development/plan-generation.md)
- [AI Coach Service architecture](docs/architecture/ai-coach-service.md) · [Plan-change workflow](docs/architecture/plan-change-workflow.md)
- [AI Coach Service API](docs/api/ai-coach-service.md) · [AI coach LLM integration](docs/integrations/ai-coach-llm.md) · [AI coach testing](docs/development/ai-coach-testing.md)
- [Progress Service architecture](docs/architecture/progress-service.md) · [Analytics projections and formulas](docs/architecture/analytics-projections.md)
- [Progress GraphQL API](docs/api/progress-graphql.md) · [Activity gRPC API](docs/api/activity-grpc.md) · [Progress consumers](docs/events/progress-consumers.md) · [Analytics rebuild](docs/development/analytics-rebuild.md)
- [Garmin API research](docs/integrations/garmin-api-research.md) · [Garmin setup and testing](docs/integrations/garmin-setup.md)
- [Contracts package](contracts/README.md): event envelope and topic names
- [Authentication design](docs/authentication/overview.md): token validation, authorization, test identity provider
- [Entra External ID setup](docs/authentication/entra-external-id-setup.md): manual tenant and app registration steps
- [Auth package](auth/README.md): `runcloud_auth`, vendored into each service

## Limitations (local environment)

A single PostgreSQL server and a single Kafka broker are **not highly available**; they are meant
for local development. All credentials in `.env.example` are development placeholders.
