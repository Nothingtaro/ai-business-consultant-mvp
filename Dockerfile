# syntax=docker/dockerfile:1
#
# The React workspace and the API in one image: FastAPI serves the built
# workspace from web/dist, one process and one worker.
#
#   docker compose up --build        # http://localhost:8000
#
# Runs, history and daily spend live in /app/state (SQLite) and checkpoints in
# /app/logs; mount both on persistent volumes (docker-compose.yml does).

# --- 1. Build the React workspace ---------------------------------------------
FROM node:26-alpine AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

# --- 2. The API ----------------------------------------------------------------
FROM python:3.11-slim-bookworm

# Pango, HarfBuzz and libthai render the PDF deck and memo.
# The report fonts are bundled in assets/report/fonts, so no font packages.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 libthai0 \
 && rm -rf /var/lib/apt/lists/*

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
# requirements.txt is a lock: exact versions with hashes, so a changed or
# substituted package fails the build.
COPY requirements.txt ./
RUN pip install --require-hashes -r requirements.txt

# The code stays owned by root and read-only to the app; only state/ and logs/
# are writable. .dockerignore keeps secrets, local data and notes out.
COPY . .
COPY --from=web /web/dist ./web/dist
RUN useradd --create-home --uid 10001 app \
 && mkdir -p state logs \
 && chown app:app state logs

USER app
EXPOSE 8000
VOLUME ["/app/state", "/app/logs"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/meta', timeout=4)"

# Behind a reverse proxy, set FORWARDED_ALLOW_IPS to the proxy's address so
# uvicorn takes the client address and https from its X-Forwarded-* headers
# (docs/deployment.md). Never "*": then any client can claim any address.
CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", \
     "--proxy-headers", "--no-server-header"]
