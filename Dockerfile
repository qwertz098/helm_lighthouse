# ── Build stage: compiles any wheel that has no prebuilt binary for the platform ──
FROM python:3.12-slim AS builder
RUN apt-get update && apt-get install -y --no-install-recommends gcc \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip wheel --no-cache-dir --wheel-dir /wheels -r requirements.txt

# ── Runtime stage: no compiler, no pip ──
FROM python:3.12-slim

WORKDIR /app

# Bind-mount the wheels instead of copying them, so they add no image layer
RUN --mount=type=bind,from=builder,source=/wheels,target=/wheels \
    pip install --no-cache-dir --no-index /wheels/*.whl \
    && pip uninstall -y pip

COPY app/ ./app/
COPY templates/ ./templates/
COPY static/ ./static/

# Scripts and styles are compressed once here, not for every request (app/assets.py)
RUN find static -type f \( -name '*.js' -o -name '*.css' -o -name '*.svg' \) -exec gzip -k -9 {} +

# The app runs as "app" (uid 1000), not as root; the code in /app stays root's and
# read-only for it. docker-entrypoint.sh hands /data to it and then drops root.
COPY --chmod=755 docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN sed -i 's/\r$//' /usr/local/bin/docker-entrypoint.sh \
    && useradd --uid 1000 --user-group --no-create-home --home-dir /app --shell /usr/sbin/nologin app \
    && mkdir -p /data/issues /data/docs \
    && chown -R app:app /data

EXPOSE 8080

# HELM_FROZEN: the app files in the image never change, so nothing is checked on disk
# per request (templates, static file versions).
# MALLOC_ARENA_MAX: glibc otherwise keeps a malloc arena per thread, which costs
# RAM on small devices for no gain in this mostly single-threaded app
ENV APP_HOST=0.0.0.0 \
    APP_PORT=8080 \
    APP_CONFIG=/data/config.yaml \
    PYTHONPATH=/app \
    MALLOC_ARENA_MAX=2 \
    HELM_FROZEN=1

VOLUME ["/data"]

# Release shown on the settings page; the workflow and the edge build scripts pass git describe
ARG APP_RELEASE=dev
ENV APP_RELEASE=${APP_RELEASE}

ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
CMD ["sh", "-c", "exec uvicorn app.main:app --host ${APP_HOST} --port ${APP_PORT}"]
