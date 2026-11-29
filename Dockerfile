# syntax=docker/dockerfile:1

FROM python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /build

COPY pyproject.toml README.md LICENSE ./
COPY src ./src

RUN pip install --no-cache-dir --upgrade pip build \
    && pip wheel --no-cache-dir --no-deps --wheel-dir /wheels .

FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    AGENT_SDK_MODE=enforcing \
    AGENT_SDK_DB_PATH=/data/idempotency.db \
    AGENT_SDK_MAX_BODY_BYTES=1048576 \
    AGENT_SDK_ENABLE_GLOBAL_ROLLBACK=false

RUN groupadd --gid 10001 agentuser \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin agentuser \
    && mkdir -p /data /app \
    && chown -R agentuser:agentuser /data /app

WORKDIR /app

COPY --from=builder /wheels /wheels
RUN pip install --no-cache-dir /wheels/*.whl "uvicorn>=0.32.0" \
    && rm -rf /wheels

COPY --chown=agentuser:agentuser examples ./examples

VOLUME ["/data"]

USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/mcp/health', timeout=3)"]

CMD ["uvicorn", "examples.demo-crm.app:app", "--host", "0.0.0.0", "--port", "8000"]
