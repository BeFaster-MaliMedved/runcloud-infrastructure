# Cross-service integration tests and the TEST-ONLY identity provider (same image),
# run inside the Compose network by `make test-integration` (compose.test.yaml).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /usr/local/bin/uv

WORKDIR /workspace
COPY pyproject.toml uv.lock ./
COPY contracts ./contracts
COPY auth ./auth
RUN uv sync --frozen

COPY kafka/topics.txt ./kafka/topics.txt
COPY tests ./tests

CMD ["pytest", "-v", "tests/integration"]
