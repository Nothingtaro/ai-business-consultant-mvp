# AI Consulting OS

AI Consulting OS turns a business question, and optionally a CSV or Excel file, into a first-draft consulting answer. The answer comes first. The root cause, the options scored against doing nothing, the next actions and the evidence follow it.

A router reads each request and runs only the agents it needs. On Claude Haiku 5.5, a general question costs about $0.0015 and takes about 11 seconds. A complex decision runs up to 12 agents, costs about $0.05 and takes 3 to 4.5 minutes; asking for a deck adds one more.

The output is a draft for a person to review. The memo and deck state on the cover which model wrote them, what code computed, and that no consultant has reviewed them.

![The workspace: a full engagement with its answer first, the PDF deck and memo exports, and the agents the router ran, in parallel where they could](docs/images/workspace-report.png)

## How it works

```mermaid
flowchart LR
    R[Request<br/>+ optional data] --> RT[Router<br/>1 structured call]
    RT --> P[Planner<br/>deterministic code]
    P --> L1[Layer 1]
    L1 --> L2[Layer 2 ...]
    L2 --> A[Report assembly]
    A --> UI[Workspace<br/>PDF / PPTX / Markdown]
    K[(knowledge/<br/>standards + playbooks)] -.-> L1
    K -.-> L2
    E[[Engines<br/>financial, capacity, pilot, options]] -.-> L2
```

The router returns an intent, a problem archetype and the capabilities the request needs. The planner (`core/orchestrator.py::plan_execution`) is plain Python. It applies a whitelist per intent and adds each agent's prerequisites. It moves up one level when the router's confidence is low. For a company in financial distress (the restructuring archetype), it skips the unit-economics, capacity and pilot models, which answer a launch question. Its playbook asks the memo to size the cash need from the brief's own figures, labelled as estimates. If routing fails, it runs the full plan. Agents in the same layer of the dependency graph run in parallel threads.

| Request | Example | Mode | Agents |
|---|---|---|---|
| Not a consulting request | "Thanks, that helps" | Single | One chat reply, no analysis |
| General question | "What is a typical SaaS churn rate?" | Single | Advisor |
| Data analysis | "Renewal rate by segment" + CSV | Single | Data analyst |
| Report design | "Turn these findings into a board deck" | Selective | Framing, memo, deck |
| Problem solving | "Checkout conversion fell 18%. Why, and what first?" | Selective | Framing, root cause, issue tree, hypotheses, synthesis, options, memo |
| Complex decision | "Should we enter a second city?" | Full | 12 agents, including business case, capacity model, pilot design and critic; 13 with the deck |

The deck is written only when the request asks for slides or the user picks Full mode. Users can override the router with Quick, Focused or Full, and can turn on Web research for any run.

Every analysis agent's system prompt carries the standards in `knowledge/standards/` (answer first, MECE structure, root cause before solutions, options against doing nothing) and the playbook for the router's archetype.

Before a full engagement, an Auto run shows the plan and waits for approval. For a new problem-solving or complex request, the router can also ask up to three clarifying questions first. While a run works, the user can add up to five notes of direction, which the steps not yet started read.

A critic scores the memo. Below 4 out of 5, or with any critical gap, the memo is revised once. The deck is written after that, from the final memo and the critic's review.

In a chat thread, a follow-up reuses the thread's brief and analysis. The planner skips work already done. When nothing new is needed, the advisor answers from the existing analysis in one call.

| New request | Deck: a title and one exhibit per page |
|---|---|
| ![Request composer with the brief's fields, the mode selector, the Web toggle and the model picker](docs/images/workspace-new.png) | ![Deck pages: summary, settled hypotheses, options as Harvey balls, risk matrix, cash curve, first actions](docs/images/deck-pages.png) |

![Decision memo PDF: cover with its status and how it was made, one-page summary, first body page](docs/images/memo-pages.png)

The deck and memo pages come from a later run of the matcha-shop sample case with the current prompts, so their figures differ from the recorded example in the first screenshot. That example was recorded before the deck moved to after the memo revision, so it still lists a deck revision step.

## Results

Measured in December 2026 on Claude Haiku 5.5 with the current prompts: 22 requests run end to end, routed as a visitor's would be, and all 22 completed ([docs/evaluation-results.md](docs/evaluation-results.md)). The committed runs rebuild the table without an API key (see [Testing and evaluation](#testing-and-evaluation)).

| Request | Runs | Plan | Agents | Cost per run | Time per run |
|---|---:|---|---:|---:|---:|
| Not a consulting request | 2 | Single | 1 | $0.0007 | 5 s |
| General question | 3 | Single | 1 | $0.0015 | 11 s |
| Question about an uploaded table | 3 | Single | 1 | $0.0029 | 18 s |
| Deck from findings | 1 | Selective | 3 | $0.016 | 112 s |
| Problem solving | 8 | Selective | 7–9 | $0.024 | 129 s |
| Complex decision | 5 | Full | 9–12 | $0.048 | 222 s |

The router chose an acceptable intent for all 25 routing cases and the expected one for 23, and it never left out a required agent. It is not deterministic: two of the six sample engagements ran as problem-solving plans, which have no critic.

The data-question row was measured again after a fix. These questions used to take about 78 seconds, 66 of them in the model call that picks the analysis. That call's output schema had 15 optional fields, which made its structured-output grammar slow. With every field required, the same three cases take 15 to 19 seconds and choose the same analyses.

Quality is the weak point. A Haiku 5.5 judge with a skeptical-reviewer rubric, where 5 means executive-ready without further work, scored the six sample reports 2.17 on average. Its main complaint, in all six, was figures that disagree between sections: a break-even in the summary that differs from the model's, or a cost basis left unsettled. The engines compute each figure once; the disagreement comes from prose that restates them.

Routing replaced a fixed chain that ran all 12 agents on every request, at about $0.09 and six minutes whatever was asked.

## Quick start

Live runs need an [Anthropic API key](https://console.anthropic.com/). The recorded examples replay without one.

```bash
git clone https://github.com/Nothingtaro/ai-business-consultant-mvp.git
cd ai-business-consultant-mvp
```

With Docker:

```bash
cp .env.example .env              # then set ANTHROPIC_API_KEY; skip this line to replay examples only
docker compose up --build         # http://localhost:8000
```

Without Docker you need Python 3.11 and Node 18 or later. The PDF exports also need Pango ([setup](docs/deployment.md#pdf-deck-and-memo)); without it, everything else works and the PDF endpoints return 503.

```bash
python -m venv .venv
source .venv/bin/activate         # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env              # then set ANTHROPIC_API_KEY
uvicorn api.main:app --port 8000
```

In a second terminal:

```bash
cd web
npm install
npm run dev                       # http://localhost:5173, proxies /api to port 8000
```

To serve the workspace from the API process instead, run `npm run build` in `web/` and open http://localhost:8000.

`requirements.txt` and `requirements-dev.txt` are locks: exact versions with hashes, for every platform. To change a dependency, edit `requirements.in` or `requirements-dev.in` and rebuild the locks with the `uv pip compile` commands at the top of `requirements.in`.

## Testing and evaluation

These commands need no API key and spend nothing:

```bash
pip install -r requirements-dev.txt     # adds pytest and pypdf
python -m pytest -q                     # agents are scripted, the client is faked
npm --prefix web run typecheck
python scripts/run_eval_harness.py      # regression checks over the recorded runs in examples/runs/
python scripts/run_v2_eval.py summary examples/eval_baselines/v2-2026-12-haiku-5-5 \
  examples/eval_baselines/v2-2026-12-routing-cases-haiku-5-5 \
  --routing-results examples/eval_baselines/v2-2026-12-routing-cases-haiku-5-5/routing_results.json
python scripts/run_v2_eval.py budget --a examples/eval_baselines/v2-2026-12-haiku-5-5
```

`summary` rebuilds the Results tables from the committed runs: cost and time by request type, every run, the judge's saved scores and routing accuracy. `budget` reports the words each memo and deck prints, the fields over their word budget, and how many deck pages are visual.

PDF render tests run only when a child process can render a PDF, so the suite passes without Pango.

These spend money:

```bash
python scripts/run_v2_eval.py routing --out eval_outputs/routing_results.json  # one router call per case, 25 cases, about $0.02
python scripts/run_v2_eval.py run --set samples --out eval_outputs/v2-samples   # six engagements, about $0.25 on Haiku 5.5
```

`run_v2_eval.py pairwise` asks a judge model which of two versions of a memo or deck is better, in both orders. Add `--estimate` to price it without calling the API. `summary --judge MODEL` scores every report with a memo and saves the verdicts beside the runs. `run` copies the prompts it ran with into its output folder, so two recordings can be compared knowing what changed.

## Design decisions

- The router proposes and code decides. An open agent loop would leave cost and path unbounded, with no gain, because the agents and their dependencies are fixed. A fixed chain made every request pay for 12 agents. Every planner rule has an offline test in `tests/test_orchestrator.py`.
- Haiku 5.5 is the default model. A complex decision costs about $0.05 on it; the same tokens at Sonnet 5.5's prices would cost 20 times as much. The harness supplies what a small model lacks: code computes figures, each agent reads only the context it declares, `knowledge/` supplies the method, and a critic reviews the memo. Sonnet 5.5 and Opus 5.5 can be picked per run, and a finished run can be rerun on another model.
- Python computes every number. Financial, capacity, pilot-design and option-scoring engines work from drivers the model proposes, and no draft schema has a field for a computed figure. Each figure carries a provenance label: management-provided, uploaded data, computed or assumption. The UI and the PDFs mark assumption-based figures as illustrative.
- `utils/llm_client.py::call_agent` is the only place the model is called. It uses server-enforced structured output and checks `stop_reason`. Each failure becomes a named error: refusal, truncation, schema, schema too complex, context budget, run budget, or provider error with its kind and whether a retry can succeed. A truncated reply is retried once at double `max_tokens`, up to 64K. A stream that breaks after it started, which the SDK does not retry, is sent again up to twice.
- Checkpoints are written atomically after every layer. A manifest hashes the input, model, prompts, schemas and knowledge base, so a resume from a checkpoint made with different inputs is refused.
- FastAPI holds no business logic. It runs the orchestrator in a background thread and streams plan and step events over server-sent events.
- No agent has a side effect. Data analysis picks one of a fixed set of pandas analyses, and code validates the columns. Uploaded data and web text are fenced as untrusted. Web research is opt-in and never routed: it runs Anthropic's server-side search and fetch in a separate call, source links come from the API's results, and claims that cite no real source are dropped.
- Runs belong to an anonymous HttpOnly cookie. Only its SHA-256 hash is stored, in SQLite, and another visitor's run answers 404. On the server's key, spend is capped per visitor and for everyone per UTC day, and runs are limited per IP per hour. By default a conversation is deleted 30 days after its latest message.
- The page is served with a Content Security Policy that allows only its own scripts and styles, and is never framed. API responses are not cached, and HSTS is sent over https.
- Stop takes effect at the next safe point. The call in flight finishes and is saved, and Resume continues without paying for finished steps.
- Exports carry the analysis only. The agent list, the critic's score and empty sections stay out.
- The memo revision reads its own context from the memo call's cache, and the deck is written once, after it.
- The decision memo is a PDF rendered from HTML with WeasyPrint. It has a cover with its status and a statement of how it was made, a one-page summary, at most six body pages, and appendices.
- Each field the memo and deck print has a word budget. The prompt states it and `core/text_budget.py` holds the same number. Budgets are measured, never enforced by cutting text. They cut the printed words by more than half, from 3,752 to about 1,760 a run. After the memo prompt was told to stage a pilot's spend and to withdraw figures that disagree, a Sonnet 5.5 judge rated the shorter memos even with the longer ones: 2 wins, 2 losses and 2 ties in 6 cases ([details](docs/evaluation-results.md#word-budgets-added-by-hand)).
- The deck is a 16:9 PDF built from the memo's context, so its slide titles are the memo's section headings in the same order. A test checks this. Each page is fitted to its slide: the deck is laid out once at nine sizes of type and spacing, and each page takes the largest that keeps it on one page. A page too long even at the smallest size continues on a ", cont." page instead of being cut.
- The PowerPoint file is the same deck, page for page, as an editable copy: native tables, charts drawn from the engine's numbers, Harvey balls as glyphs a reader can retype, and the risk matrix drawn with shapes.
- A deck body page is a title and one exhibit. The evidence page shows a data table, ranked root-cause drivers or settled hypotheses with status marks. Option scores are Harvey balls, risks sit on a 3x3 likelihood-by-impact matrix, and decision gates are drawn on a track. In the six latest runs, 6 of 7 body pages are visual; the committed v2 baseline, recorded earlier, shows 5 of 7. In eight public strategy-firm decks, 63% of 181 body pages were visual. A Sonnet 5.5 judge preferred the deck with the risk matrix and callouts in 5 of 6 cases, with one tie. A version that also turned the actions and gates into a roadmap lost 5 of 6, because the roadmap dropped owners, timing and stop thresholds.

## Configuration

| Variable | Default | Description |
|---|---|---|
| `ANTHROPIC_API_KEY` | none | Needed for live runs. A visitor can paste their own key instead; the API never stores or logs it. |
| `ANTHROPIC_MODEL` | `claude-opus-5` | Model for the v1 chain's scripts; `.env.example` sets `claude-haiku-5-5`. The React workspace ignores it and defaults to `claude-haiku-5-5`. |
| `ANTHROPIC_MAX_TOKENS` | `32000` | Output ceiling per agent call. A truncated reply is retried once at double, up to 64K. |
| `MAX_RUN_COST_USD` | `10` | Spend cap per run, checked before every call. `0` turns it off. |
| `MAX_VISITOR_DAILY_COST_USD` | `1` | Daily spend per visitor on the server's key (UTC day). `0` turns it off. |
| `MAX_DAILY_COST_USD` | `5` | Daily spend for all visitors on the server's key. `0` turns it off. |
| `MAX_SERVER_KEY_RUNS_PER_IP_PER_HOUR` | `30` | Runs on the server's key per client IP per rolling hour, held in memory. `0` turns it off. |
| `MAX_RUNS_PER_IP_PER_HOUR` | `60` | New or resumed runs per client IP per rolling hour, on any key. `0` turns it off. |
| `MAX_UPLOADS_PER_IP_PER_HOUR` | `30` | Dataset uploads per client IP per rolling hour. `0` turns it off. |
| `MAX_EXPORTS_PER_IP_PER_HOUR` | `60` | Downloads (memo, deck, PowerPoint, Markdown) per client IP per rolling hour. `0` turns it off. |
| `MAX_DATASETS_MB` | `512` | Memory all uploaded tables may hold together; the oldest leave first. `0` turns it off. |
| `RUN_RETENTION_DAYS` | `30` | A conversation and its checkpoints are deleted this many days after its latest message. `0` keeps everything. |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | Read by uvicorn: the reverse proxy whose `X-Forwarded-For` and `X-Forwarded-Proto` are trusted. Set it to the proxy's address, never `*`. |
| `MAX_RUN_SECONDS` | `1800` | A run still going after this long stops at its next safe point; Resume continues it. `0` turns it off. |
| `ANTHROPIC_FALLBACKS` | `1` | Re-serve a refusal on the fallback model, for models that have one (not Haiku 5.5). |
| `ANTHROPIC_CACHE_CONTEXT` | `0` | Cache the shared context. Off, because each agent's output schema is part of the cache key, so no other agent can read the entry. |
| `PROMPTS_DIR`, `KNOWLEDGE_DIR` | `prompts`, `knowledge` | Override the prompt and knowledge-base directories. |
| `WEASYPRINT_DLL_DIRECTORIES` | `C:/msys64/ucrt64/bin` | Windows only: where MSYS2's Pango DLLs live. |

The daily caps and `MAX_SERVER_KEY_RUNS_PER_IP_PER_HOUR` apply only to the server's key; the other per-IP limits apply to every request. A request body is capped at 1 MB, and an upload at 20 MB. Hosting notes are in [docs/deployment.md](docs/deployment.md).

## Project structure

```text
api/            FastAPI: runs, server-sent events, uploads, exports, recorded examples
web/            React and TypeScript workspace (Vite)
core/           router, planner, schemas, engines, run state, manifest
agents/         one module per agent (18)
prompts/        agent prompt templates (Markdown)
knowledge/      3 standards and 8 archetype playbooks loaded into system prompts
tools/          data profiler and fixed pandas analyses
utils/          Claude client, prompt loader, PDF, PowerPoint and Markdown exporters
assets/report/  memo and deck templates, style sheets, IBM Plex fonts (OFL)
scripts/        evaluation, recording and deck preview scripts
examples/       sample cases, eval sets, baselines and recorded runs
tests/          offline test suite
docs/           deployment, evaluation results, v1 chain, images
```

## Limitations

- Outputs are AI-generated first drafts and need human review before any business use.
- Drivers the user does not supply are assumptions. The engines compute from them deterministically, but they are not a validated financial or operating model.
- Web research draws on public pages of mixed quality. Each fact shows its source and a confidence level, but no person has checked it. `knowledge/benchmarks/` stays empty until someone curates sourced numbers.
- The PowerPoint deck sizes each page from an estimate of how much text a line holds, not from a measured layout as the PDF deck does, so its pages can leave more space at the bottom.
- Runs belong to a browser cookie, not an account. Clearing cookies or switching browsers starts a new history. One API process with one worker serves all runs.
- Uploaded datasets are held in memory: a visitor keeps their newest three, each for a day. After that, or after a restart, a run that used one cannot resume until the file is uploaded again.
- The 1-5 judge is Haiku 5.5, the model that wrote the reports. Its scores are useful for comparing runs, not as absolute grades.

## Documentation

| Document | What it covers |
|---|---|
| [docs/evaluation-results.md](docs/evaluation-results.md) | Cost, time, routing accuracy and judged quality of the current version |
| [docs/deployment.md](docs/deployment.md) | Docker, hosting, Pango, spending caps, reverse proxy, retention |
| [SECURITY.md](SECURITY.md) | How to report a vulnerability privately |
| [docs/v1-fixed-chain.md](docs/v1-fixed-chain.md) | The 12-step v1 chain kept as the A/B reference, and how to record a run |

## License

[PolyForm Noncommercial 1.0.0](LICENSE). You may use, change and share this project for noncommercial purposes only, such as personal study, research or teaching. Any commercial use needs a separate written license from the author. The IBM Plex fonts in `assets/report/fonts/` keep their own license, the SIL Open Font License.

This project is not legal, financial or professional advice.
