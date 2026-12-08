# Deployment

Two ways to host the project. Both read the same environment variables (see `.env.example`); set them as platform secrets, never in a committed `.env`.

## Docker (recommended)

One image holds the API and the built React workspace, with Pango for the PDFs:

```bash
cp .env.example .env      # optional: add ANTHROPIC_API_KEY and the caps below
docker compose up --build # http://localhost:8000
```

- **Build.** The `Dockerfile` has two stages. Node builds `web/dist`; the second stage is Python 3.11 slim with Pango, HarfBuzz and libthai, which the PDF deck and memo need. The report fonts are bundled, so no font packages are installed.
- **Runtime.** The app runs as an unprivileged user with one uvicorn worker. The code is read-only to it; only `/app/state` and `/app/logs` are writable.
- **Data.** `docker-compose.yml` mounts `/app/state` (SQLite: runs, history, daily spend) and `/app/logs` (checkpoints) on named volumes. These survive `docker compose down`; `down -v` deletes them.
  - To use a host directory instead, make it writable by user id 10001.
- **Settings.** They come from `.env` when it exists. `.dockerignore` keeps `.env`, local data, tests and notes out of the image, so a key is never baked into it.
- **Health.** `GET /api/meta` is the health check.

On a platform that runs containers, build from the `Dockerfile` and attach a persistent disk at `/app/state` and `/app/logs`. Set the variables below as platform secrets.

## React workspace + FastAPI without Docker

Build the web app once; FastAPI then serves it and the API from one process.

```bash
pip install -r requirements.txt
cd web && npm ci && npm run build && cd ..
uvicorn api.main:app --host 0.0.0.0 --port $PORT
```

`api/main.py` serves `web/dist` when it exists. One instance and one worker is the supported shape.

### PDF deck and memo

The PDF deck and memo are rendered by WeasyPrint, which needs the Pango text libraries from the system. Without them the server still runs; only the PDF exports answer 503. The Docker image installs them.

- Debian or Ubuntu: `apt-get install libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 libthai0`
- macOS: `brew install pango`
- Windows: install [MSYS2](https://www.msys2.org/), then run `pacman -S mingw-w64-ucrt-x86_64-pango` in its shell. The exporter finds `C:/msys64/ucrt64/bin` by itself; set `WEASYPRINT_DLL_DIRECTORIES` if MSYS2 is elsewhere. Without it, another program's GLib on `PATH` (Tesseract ships one) can crash the process when the first PDF is rendered.

The fonts are in `assets/report/fonts/` and are embedded in each PDF, so the server needs no font packages.

Runs, their history and the spend that the daily caps count are stored in SQLite at `state/workspace.db`; checkpoints go to `logs/run_state/`. Put both on a persistent disk. On a host whose disk is wiped at each restart or deploy, history disappears and the daily caps start again from zero.

Leaving `ANTHROPIC_API_KEY` unset is a valid deployment: the recorded examples in `examples/runs/` replay without a key, and a visitor can paste their own key, which is held in the browser tab and never stored or logged by the API.

Suggested settings for a public demo:

| Variable | Value | Why |
|---|---|---|
| `ANTHROPIC_MODEL` | `claude-haiku-5-5` | ~$0.02–0.05 per routed run |
| `MAX_RUN_COST_USD` | `0.5` | Hard stop well above a normal Haiku run |
| `MAX_VISITOR_DAILY_COST_USD` | `1` | One visitor's daily spend on the demo key |
| `MAX_DAILY_COST_USD` | `5` | Everyone's daily spend on the demo key |
| `MAX_SERVER_KEY_RUNS_PER_IP_PER_HOUR` | `30` | A new visitor cookie resets the per-visitor cap; this one follows the client IP |
| `FORWARDED_ALLOW_IPS` | the reverse proxy's address or network | Otherwise every visitor shares the proxy's IP; `*` lets a client claim any address |
| `RUN_RETENTION_DAYS` | `30` or less | What visitors typed and uploaded is deleted with the conversation |
| `MAX_DATASETS_MB` | about a quarter of the container's memory | Uploaded tables stay in memory until they expire or are pushed out |

While a run on the demo key works, it holds its whole run cap against the daily caps, because its final cost is only known when it ends. The unused part comes back when it finishes. `MAX_RUN_COST_USD` therefore also sets how many runs can work at once: with the values above, two per visitor and ten in all. Left at the default of $10, one run would hold a visitor's whole $1 allowance.

The API also limits what any request costs the server, whoever's key it carries: runs, uploads and downloads per client IP per hour (see the configuration table in the README), a 1 MB cap on request bodies and 20 MB on uploads, and two document renders at a time. Set the proxy's own body limit to about 21 MB, so it refuses oversized uploads before they reach the app.

### Behind a reverse proxy

The app never reads `X-Forwarded-For` itself. uvicorn does, and only from a peer listed in `FORWARDED_ALLOW_IPS` (default `127.0.0.1`). From a trusted proxy it takes the client address and the scheme (`X-Forwarded-Proto`), reading the address chain from the right, so an address a client sends ahead of the proxy's entry is never used.

- Set `FORWARDED_ALLOW_IPS` to the proxy's address, or its Docker network such as `172.18.0.0/16`. Never `*`: then any client can claim any address and step around the per-IP limits.
- Without it, every visitor has the proxy's address, so the per-IP limits apply to all visitors together, and the app sees plain http behind a TLS proxy: the visitor cookie is not marked `Secure` and HSTS is not sent.
- Terminate TLS at the proxy and have it set `X-Forwarded-Proto`.

The app sets `Content-Security-Policy`, `X-Frame-Options`, `X-Content-Type-Options`, `Referrer-Policy`, `Cache-Control: no-store` on the API, and HSTS over https. A proxy that adds its own copies of these should match or drop them.

### Retention

A conversation is deleted, with its runs and checkpoints, `RUN_RETENTION_DAYS` after its latest message; a conversation with a run still working is kept until it ends. The check runs at most once an hour, when someone opens the workspace or starts a run. Deleted runs' spend on the server's key stays counted for the day's caps. Checkpoints the eval scripts write to the same folder are not touched.
