#!/bin/bash
# Builds and tests every repository on its own, exactly as its CI does (no shared state).
# Requires: uv, node/npm, docker. Set SKIP_DOCKER=1 to skip image builds.
set -uo pipefail
source "$(dirname "$0")/repos.sh"

failures=()
run() {
    local repo="$1"; shift
    echo; echo "=================== ${repo}"
    if ! (cd "${RUNCLOUD_WORKSPACE}/${repo}" && "$@"); then
        failures+=("${repo}")
    fi
}

python_checks() {
    set -e
    uv sync --frozen
    uv run ruff check .
    uv run ruff format --check .
    uv run pytest -q
    [[ "${SKIP_DOCKER:-0}" == 1 ]] || docker build -q -t "runcloud/${PWD##*/runcloud-}:check" .
}

frontend_checks() {
    set -e
    npm ci --no-audit --no-fund
    npm run lint
    npm run typecheck
    npm test
    npm run build
    [[ "${SKIP_DOCKER:-0}" == 1 ]] || docker build -q -t runcloud/frontend:check .
}

infrastructure_checks() {
    set -e
    uv sync --frozen
    uv run ruff check .
    uv run ruff format --check .
    uv run pytest -q
    [[ -f .env ]] || cp .env.example .env
    docker compose config --quiet
}

for repo in "${RUNCLOUD_PYTHON_SERVICES[@]}"; do run "${repo}" python_checks; done
run runcloud-frontend frontend_checks
run runcloud-infrastructure infrastructure_checks

echo
if (( ${#failures[@]} )); then
    echo "FAILED: ${failures[*]}"
    exit 1
fi
echo "All repositories passed."
