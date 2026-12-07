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
| `TRUST_PROXY_HEADERS` | `1` only behind a proxy that overwrites `X-Forwarded-For` | Otherwise every visitor shares the proxy's IP, or a client can spoof its own |

While a run on the demo key works, it holds its whole run cap against the daily caps, because its final cost is only known when it ends. The unused part comes back when it finishes. `MAX_RUN_COST_USD` therefore also sets how many runs can work at once: with the values above, two per visitor and ten in all. Left at the default of $10, one run would hold a visitor's whole $1 allowance.

## Streamlit (v1 fixed chain)

### Streamlit Community Cloud

1. Create a new app from the repository with entry point `app.py`.
2. Add secrets:

```toml
ANTHROPIC_API_KEY = "your_anthropic_api_key_here"
ANTHROPIC_MODEL = "claude-haiku-5-5"
```

With no key and at least one recorded run in `examples/runs/`, the app boots into demo mode, so a public link costs nothing. `runtime.txt` requests Python 3.11. `logs/` and `eval_outputs/` are ephemeral on hosted platforms.

### Render

- Build: `pip install -r requirements.txt`
- Start: `streamlit run app.py --server.port $PORT --server.address 0.0.0.0`
- Environment: `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL`
