# Pinned by digest (python:3.13-slim as of 2026-10-07); bump deliberately.
FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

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
