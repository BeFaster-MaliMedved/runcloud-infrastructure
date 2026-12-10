.DEFAULT_GOAL := help
COMPOSE     := docker compose
COMPOSE_DEV := docker compose -f compose.yaml -f compose.dev.yaml
COMPOSE_TEST := docker compose -f compose.yaml -f compose.test.yaml
COMPOSE_DEVAUTH := docker compose -f compose.yaml -f compose.test.yaml -f compose.devauth.yaml
SERVICES    := user-service activity-service training-service coach-service progress-service
DB          ?= user_db

.PHONY: help env up up-dev down reset ps logs migrate migrate-status db-init psql \
        kafka-topics kafka-describe test test-contracts test-integration test-repos lint \
        clone status sync-auth check-auth sync-proto check-proto test-auth gateway-reload up-devauth \
        trigger-sync rebuild-projections verify-projections \
        progress-status progress-rebuild progress-verify progress-dead-letters

help: ## Show available commands
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-18s %s\n", $$1, $$2}'

# ------------------------------------------------------------------ stack
env: ## Create .env from .env.example (does not overwrite)
	@test -f .env && echo ".env already exists" || (cp .env.example .env && echo "created .env")

up: ## Build and start the full stack in the background (Entra mode)
	$(COMPOSE) up --build -d --remove-orphans

up-dev: ## Like `up`, plus host ports for services, PostgreSQL and Kafka (127.0.0.1 only)
	$(COMPOSE_DEV) up --build -d

up-devauth: ## Like `up`, but with DEVELOPMENT sign-in (test identity provider, no Entra tenant)
	$(COMPOSE_DEVAUTH) up --build -d --wait
	@echo "Development sign-in: http://localhost:3000 (local use only; 'make up' restores Entra mode)"

down: ## Stop the stack (keeps data volumes; also stops the test identity provider)
	$(COMPOSE_DEVAUTH) --profile test down

reset: ## Stop the stack and DELETE all local data (PostgreSQL + Kafka volumes)
	$(COMPOSE) --profile test down -v --remove-orphans

ps: ## Show container status and health
	$(COMPOSE) ps -a

logs: ## Follow logs (all, or one: make logs S=user-service)
	$(COMPOSE) logs -f --tail=100 $(S)

# ------------------------------------------------------------------ database
migrate: ## Apply Alembic migrations in every running service container
	@for s in $(SERVICES); do echo "== $$s"; $(COMPOSE) exec -T $$s alembic upgrade head || exit 1; done

migrate-status: ## Show the current Alembic revision of every service
	@for s in $(SERVICES); do echo "== $$s"; $(COMPOSE) exec -T $$s alembic current || exit 1; done

db-init: ## Re-run the (idempotent) database/role initialization script
	$(COMPOSE) exec -T postgres bash /docker-entrypoint-initdb.d/01-create-service-databases.sh

psql: ## Open psql as the superuser (make psql DB=activity_db)
	$(COMPOSE) exec postgres sh -c 'psql -U "$$POSTGRES_USER" -d $(DB)'

# ------------------------------------------------------------------ activity sync
trigger-sync: ## Queue scheduled (incremental) syncs for all healthy connections, like the future timer
	$(COMPOSE) exec -T activity-service python -m app.cli trigger-scheduled-sync

# ------------------------------------------------------------------ training plans
rebuild-projections: ## Rebuild the training-plan read model from the event store (PLAN_ID=... for one)
	$(COMPOSE) exec -T training-service python -m app.cli rebuild-projections $(if $(PLAN_ID),--plan-id $(PLAN_ID))

verify-projections: ## Compare the training-plan read model with a fresh replay of the event store
	$(COMPOSE) exec -T training-service python -m app.cli verify-projections

# ------------------------------------------------------------------ progress analytics
progress-status: ## Analytics freshness: worker heartbeat, consumer lag, dead letters, rebuilds
	$(COMPOSE) exec -T progress-service python -m app.cli status

progress-rebuild: ## Rebuild analytics from the source services (USER_KEY=<user key> for one user)
	$(COMPOSE) exec -T progress-service python -m app.cli rebuild $(if $(USER_KEY),--user $(USER_KEY),--all)

progress-verify: ## Compare one user's analytics with the Activity Service (USER_KEY=...)
	$(COMPOSE) exec -T progress-service python -m app.cli verify --user $(USER_KEY)

progress-dead-letters: ## List events the progress worker could not process
	$(COMPOSE) exec -T progress-service python -m app.cli dead-letters

# ------------------------------------------------------------------ kafka
kafka-topics: ## List Kafka topics
	$(COMPOSE) exec kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 --list

kafka-describe: ## Describe Kafka topics (partitions, replicas)
	$(COMPOSE) exec kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 --describe

# ------------------------------------------------------------------ quality
lint: ## Lint the Python code in this repository
	uv run ruff check .
	uv run ruff format --check .
	uv run ruff check --config auth/pyproject.toml auth

test-contracts: ## Unit-test the shared contracts and auth packages
	uv run pytest -v

test-auth: ## Unit-test only the shared auth package
	uv run pytest -v auth/tests

test-integration: ## Start the stack with the TEST identity provider, run integration tests, restore
	$(COMPOSE_TEST) up --build -d --wait
	@$(MAKE) --no-print-directory gateway-reload
	$(COMPOSE_TEST) --profile test run --rm --build integration-tests; status=$$?; \
	  if [ $$status -eq 0 ]; then echo "Rebuilding analytics from the source services (verified)..."; \
	    $(COMPOSE) exec -T progress-service python -m app.cli rebuild --all; status=$$?; fi; \
	  echo "Restoring normal (Entra) configuration..."; \
	  $(COMPOSE_TEST) rm -sf test-idp >/dev/null 2>&1; $(COMPOSE) up -d --wait >/dev/null 2>&1; \
	  exit $$status

gateway-reload: ## Reload kong/kong.yml into the running gateway (no restart)
	$(COMPOSE) exec -T kong kong reload

test: lint test-contracts test-integration ## Lint, contract tests and integration tests

test-repos: ## Build and test every sibling repository independently
	./scripts/test-all-repos.sh

# ------------------------------------------------------------------ workspace
clone: ## Clone any missing sibling repositories next to this one
	./scripts/clone-repos.sh

status: ## Show git status of all seven repositories
	./scripts/repos-status.sh

sync-auth: ## Copy auth/src/runcloud_auth into every service repository
	./scripts/sync-auth.sh

check-auth: ## Fail if any service's runcloud_auth copy differs from auth/src/runcloud_auth
	./scripts/sync-auth.sh --check

sync-proto: ## Generate gRPC code from contracts/proto into the activity and progress services
	./scripts/sync-proto.sh

check-proto: ## Fail if a service's generated gRPC code differs from contracts/proto
	./scripts/sync-proto.sh --check
