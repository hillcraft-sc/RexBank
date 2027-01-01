# Pinned by digest (python:3.13-slim as of 2026-10-07); bump deliberately.
FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 FIN_SECRETS=env TZ=UTC
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl ca-certificates tzdata sqlite3 \
 && rm -rf /var/lib/apt/lists/*

# Run as a regular user whose UID matches the owner of ./data on the host.
ARG UID=1000
ARG GID=1000
# A group id the base image already has (20 is a Mac's "staff", and "dialout" here) is reused, not recreated.
RUN (getent group "$GID" >/dev/null || groupadd -g "$GID" app) && useradd -m -u "$UID" -g "$GID" app

WORKDIR /app
COPY requirements.lock .
# The venv lives at /app/.venv, as in a checkout. Exact versions, verified by hash.
RUN python -m venv /app/.venv && /app/.venv/bin/pip install --require-hashes --no-deps -r requirements.lock

# The data folder exists in the image, owned by the app, so a named volume mounted there starts out writable
# (the ready-made install, docs/install.md); a ./data folder from the host replaces it as before.
RUN mkdir -p /app/data && chown "$UID:$GID" /app/data
USER app

COPY --chown=$UID:$GID . .

EXPOSE 8000
HEALTHCHECK --interval=60s --timeout=5s CMD curl -fs http://127.0.0.1:8000/healthz || exit 1
CMD [".venv/bin/python", "server.py"]
