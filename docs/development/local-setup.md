# Local development guide

The [root README](../../README.md) covers setup, start/stop, access and tests. This guide has the
details.

## Configuration convention

- **Everything is configured through environment variables.** Nothing environment-specific
  (hostnames, credentials) is hard-coded in application code.
- **Stack level:** `runcloud-infrastructure/.env` (from `.env.example`) holds every local
  setting. Compose builds each service's environment from it and gives each service **only its
  own** `DATABASE_URL`.
- **Service level:** variables are upper-case versions of the `Settings` fields in
  `app/core/config.py` (`DATABASE_URL`, `APP_ENV`, `LOG_LEVEL`, `DB_CONNECT_TIMEOUT_SECONDS`,
  `AUTH_TENANT_ID`, `AUTH_OIDC_METADATA_URL`, `AUTH_AUDIENCE`, `AUTH_REQUIRED_SCOPES`, …),
  plus `UVICORN_ROOT_PATH` (gateway prefix, read by Uvicorn) and `RUN_MIGRATIONS` (container
  entrypoint). Each service repository has its own `.env.example` for running outside Docker.
- **Validation at startup:** a missing or invalid value stops the service with one message
  listing every problem, e.g.

  ```
  ConfigurationError: user-service: invalid configuration
    - DATABASE_URL: Field required
  Set these environment variables or add them to a .env file (see .env.example).
  ```

- `.env` files are git-ignored in every repository. Values in `.env.example` are development
  placeholders only.

## PostgreSQL

One `postgres:17-alpine` container, data in the `postgres-data` volume.

[`postgres/init/01-create-service-databases.sh`](../../postgres/init/01-create-service-databases.sh)
runs automatically **only when the data volume is empty** (first start or after `make reset`):

| Database | Role | Privileges |
|---|---|---|
| `user_db` | `user_app` | owner of `user_db`; nothing else |
| `activity_db` | `activity_app` | owner of `activity_db`; nothing else |
| `training_db` | `training_app` | owner of `training_db`; nothing else |
| `coach_db` | `coach_app` | owner of `coach_db`; nothing else |
| `progress_db` | `progress_app` | owner of `progress_db`; nothing else |

- Roles are `NOSUPERUSER NOCREATEDB NOCREATEROLE`.
- `CONNECT` is revoked from `PUBLIC` on all service databases and on `postgres`/`template1`, so
  a role can connect **only** to its own database.
- The superuser (`POSTGRES_SUPERUSER`) is used only by the container and for administration.
- The script is idempotent. After changing passwords in `.env` on an existing volume, run
  `make db-init` (it updates role passwords and grants), then `docker compose up -d` to restart
  the services with the new URLs.

Useful commands:

```bash
make psql                     # superuser shell on postgres
make psql DB=activity_db      # superuser shell on a service database
make up-dev                   # expose 127.0.0.1:5432 for host tools / service DB tests
```

### Migrations

Each service repository contains `alembic.ini` and `alembic/`. `alembic/env.py` reads
`DATABASE_URL` from the service settings, so a service can only ever migrate its own database.

```bash
make migrate                          # all running containers (also runs at container start)
make migrate-status
docker compose exec user-service alembic downgrade base   # one service, inside its container
cd ../runcloud-user-service && uv run alembic revision -m "add profiles"   # new migration
```

The initial migration `0001` creates a single-row `schema_info` table holding the service name.
It demonstrates (and the integration tests check) that each service creates and reads its own
schema.

## Kafka

One `apache/kafka:4.3.2` container in **KRaft combined mode** (broker + controller, no
ZooKeeper). Data is in the `kafka-data` volume.

| Listener | Address | Used by |
|---|---|---|
| `INTERNAL` | `kafka:9092` | containers on the Compose network |
| `HOST` | `localhost:9094` | host tools; published only with `make up-dev` (127.0.0.1) |
| `CONTROLLER` | `kafka:9093` | KRaft quorum (internal) |

Topics are listed in [`kafka/topics.txt`](../../kafka/topics.txt) and created by the one-shot
`kafka-init` container (idempotent, `--if-not-exists`). Automatic topic creation is disabled,
so a typo in a topic name fails loudly instead of creating a new topic.

| Topic | Partitions | Replication |
|---|---|---|
| `runcloud.activities` | 3 | 1 |
| `runcloud.training-plans` | 3 | 1 |
| `runcloud.workouts` | 3 | 1 |
| `runcloud.sync` | 3 | 1 |

Add a topic: append it to `topics.txt` and to `contracts/src/runcloud_contracts/topics.py` (a
test checks they match), then `docker compose up -d kafka-init`.

Inspect:

```bash
make kafka-topics
make kafka-describe
docker compose exec kafka /opt/kafka/bin/kafka-console-consumer.sh \
    --bootstrap-server localhost:9092 --topic runcloud.activities --from-beginning
docker compose exec kafka /opt/kafka/bin/kafka-console-producer.sh \
    --bootstrap-server localhost:9092 --topic runcloud.sync
```

**Not highly available:** one broker, replication factor 1. Local development only.

Producers: the `activity-worker` publishes `activity.*` events to `runcloud.activities` from the
Activity Service's transactional outbox ([formats](../events/activity-events.md)). If Kafka is
down, events wait in `outbox_events` and are published once it is back.

## Activity worker

`activity-worker` runs the Activity Service image with `python -m app.worker`: it executes Garmin
or demo synchronization jobs and publishes the outbox. It has no ports; its health check reads a
heartbeat file. `make trigger-sync` queues scheduled syncs (as the Azure timer will in M8). Its
secrets come from `.env`: `ACTIVITY_CREDENTIALS_ENCRYPTION_KEYS` and `INTERNAL_SERVICE_TOKEN`
(development placeholders in `.env.example`).

## Running a service outside Docker

```bash
make up-dev                                  # in runcloud-infrastructure: DB on 127.0.0.1:5432
cd ../runcloud-user-service
cp .env.example .env                         # use the password from the infrastructure .env
make install && make run                     # http://localhost:8101/docs
```

## Tests in detail

| Level | Where | Needs |
|---|---|---|
| Service unit tests | each service: `make test` | nothing (DB outage is simulated) |
| Service DB tests | each service: `TEST_DATABASE_URL=... make test` | a PostgreSQL database (CI uses a service container) |
| Contracts | here: `make test-contracts` | nothing |
| Auth package | here: `make test-auth` | nothing (test identity provider in memory) |
| Frontend | `runcloud-frontend`: `npm test` | nothing (MSAL and fetch are mocked) |
| Cross-service integration | here: `make test-integration` | Docker; starts the stack with `compose.test.yaml` (test-only identity provider), runs **inside** the Compose network, then restores the normal configuration |
| All repositories independently | here: `make test-repos` | uv, Node.js, Docker |

CI: every repository has its own workflow. This repository's workflow additionally checks out
all seven repositories, starts the stack and runs the integration tests.

## Development sign-in (no Entra tenant)

`make up-devauth` starts the stack with a development sign-in page (any username, no password)
backed by the test identity provider; `make up` switches back. Details and safeguards:
[authentication design](../authentication/overview.md#development-sign-in-mode).

## Shared auth package (`runcloud_auth`)

The token validation code lives once, in `auth/` here, and is **vendored** into each service as
`<service>/runcloud_auth/`, so that every service builds and deploys on its own (no private
package index needed). Rules:

- Edit only `auth/src/runcloud_auth`, then run `make sync-auth` and commit the copies in each
  service repository.
- `make check-auth` (also run in this repository's CI) fails when a copy differs.
- Services exclude the copy from Ruff; it is linted and tested here (`make lint`, `make test-auth`).

## Git workflow

- Each directory under `RunCloud/` is its own Git repository with its own remote, branches and
  CI. A commit in one never affects another (`make status` shows all seven).
- Branches: `main` (deployable) and `develop` (integration); feature branches are merged into
  `develop` through pull requests.
- Never commit `.env` files, tokens, Garmin credentials or LLM API keys.

## Resetting

```bash
make down     # stop; data kept
make reset    # stop and delete volumes (all PostgreSQL + Kafka data); next `make up` re-initializes
docker compose down --rmi local   # optional: also remove the locally built images
```
