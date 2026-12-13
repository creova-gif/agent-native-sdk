# syntax=docker/dockerfile:1
# Control-plane self-host image (T11b.5 packaging).
# Build context is the REPO ROOT — the control-plane wheel depends on the
# agent-native-sdk wheel:
#   docker build -f control-plane/Dockerfile -t agent-native-plane:0.1.0 .

FROM python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /build

COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir --upgrade pip build \
    && pip wheel --no-cache-dir --no-deps --wheel-dir /wheels .

WORKDIR /build/control-plane
COPY control-plane/pyproject.toml control-plane/README.md ./
COPY control-plane/src ./src
RUN pip wheel --no-cache-dir --no-deps --wheel-dir /wheels .

FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PLANE_HOST=0.0.0.0 \
    PLANE_PORT=8400 \
    PLANE_SQLITE_PATH=/data/control_plane.db \
    PLANE_QUARANTINE_SECONDS=300 \
    PLANE_PULL_INTERVAL_SECONDS=0

RUN groupadd --gid 10001 planeuser \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin planeuser \
    && mkdir -p /data /app \
    && chown -R planeuser:planeuser /data /app

WORKDIR /app

COPY --from=builder /wheels /wheels
RUN pip install --no-cache-dir /wheels/*.whl "uvicorn>=0.32.0" "psycopg[binary]>=3.2" \
    && rm -rf /wheels

VOLUME ["/data"]

USER 10001:10001

EXPOSE 8400

HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8400/v1/health', timeout=3)"]

CMD ["python", "-m", "agent_native_control_plane"]
