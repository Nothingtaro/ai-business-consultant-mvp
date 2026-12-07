# v1 fixed chain (Streamlit)

The Streamlit app (`app.py`) runs all twelve agents in a fixed order for every request. It is kept as the A/B reference for the routed v2 workspace; see [ARCHITECTURE_V2.md](../ARCHITECTURE_V2.md) for how v2 differs. Every agent, engine and guard below is shared by both.

```bash
.venv/Scripts/streamlit run app.py      # http://localhost:8501
```

## How The Consulting Workflow Works

The workflow runs sequentially. Each step receives the original business input and all prior step outputs.

1. **Problem Framing** creates a decision question, SCQ framing, success criteria, and key unknowns.
2. **Issue Tree** structures the problem into MECE branches and high-leverage questions.
3. **Hypotheses** proposes testable hypotheses, a hypothesis tree, evidence needs, and decision impact.
4. **Analytics Planner** translates hypotheses into analytical questions, metrics, data fields, methods, expected outputs, decision relevance, priorities, and limitations.
5. **Analysis Plan** defines broader consulting workstreams, data requests, evidence register, methods, owners, and timing.
6. **Financial Assumptions** proposes drivers only (price, margin, churn, conversion, cost); `core/financial_engine.py` computes the full 18-month monthly cohort model, break-even customers, payback month, and cumulative cash from those drivers, never from model prose. See "How Numbers Are Produced" below.
7. **Support Capacity Model** proposes handle-time, escalation, repeat-contact, and onboarding-spike drivers; `core/capacity_model.py` computes safe supportable-customer ceilings and a wave-by-wave rollout plan, replacing the "ticket buffer divided by one ticket per customer" shortcut.
8. **Pilot Design** proposes a commercial smoke test and a controlled product beta as separate intents; `core/experiment_design.py` computes required offers, sample size per arm, statistical power, and feasibility, and can mark either design infeasible rather than let an inconsistent offers/conversion/target triangle reach the report.
9. **Insight Synthesis** turns the consulting work, uploaded data profile, saved analysis results, and the computed financial/capacity/pilot figures above into executive-ready insights with an explicit confidence level. Runs after those three engines (not before, as in earlier versions) so it can reconcile the business case against numbers that actually exist yet - AUDIT_FINDINGS.md finding H4.
10. **Executive Memo** drafts the recommendation, rationale, strategic options, expected impact, stakeholder lens, decision roadmap, risks, mitigations, and next steps.
11. **Deck Outline** turns the recommendation into a Pyramid Principle executive presentation structure.
12. **Critic Review** evaluates the work across clarity, MECE quality, hypothesis strength, practicality, financial logic, missing assumptions, hallucination risk, executive readiness, and red-team objections.

If the critic scores the work below 4/5, or lists any `critical_gaps` even at a passing score, `core/workflow.py` runs one bounded revision pass: the Executive Memo agent re-runs with the critic's own review now in its context and produces a corrected memo addressing the flagged weaknesses, then the Deck Outline agent re-runs to align the storyline with the revised memo. This is capped at exactly one attempt per step - a run whose critic score is still low after the revision is not revised again - and is tracked as `executive_memo_revision` / `deck_outline_revision` entries in the run-cost breakdown. Before this (AUDIT_FINDINGS.md finding H3), the critic review fed the UI only and could not change the output it was judging.

### How Numbers Are Produced

Steps 7-9 follow one rule: **the model proposes drivers, Python decides
numbers.** No revenue, margin, break-even, cash-flow, capacity ceiling, or
sample-size figure in the report originates in model prose. Each of the three
agents above is asked only for the inputs it cannot get from the input form,
and every driver is labeled `management_provided` (typed into the optional
Economics section of the input form), `computed` (derived deterministically
from other locked drivers), or `assumption` (proposed by the model, and
rendered in the report with reduced precision and an "illustrative" label).
`core/financial_engine.py`, `core/capacity_model.py`, and
`core/experiment_design.py` hold all of the arithmetic; the agents' own
Pydantic contracts (`FinancialDriverDraft`, `CapacityDriverDraft`,
`ExperimentDesignerDraft`) have no fields for revenue, margin, break-even,
capacity ceilings, sample size, or power - those types cannot be filled in by
the model even by accident.

The final Markdown export is a first-pass strategy and analytics work product. It includes:

- Executive Summary
- Decision Question
- SCQ: Situation / Complication / Question
- Success Criteria
- Issue Tree
- Hypothesis Tree
- Analytics Plan
- KPI / Driver Tree
- Data Request List
- Evidence Register
- Assumption Register
- Strategic Options Matrix
- Recommendation With Rationale
- Expected Impact
- Scenario / Sensitivity Analysis
- Risk Register With Mitigation
- 30 / 60 / 90-Day Execution Plan
- Decision Roadmap
- Stakeholder Lens: CEO / CFO / COO / Data Team
- Partner Review / Red Team Critique
- Slide Storyline Using Pyramid Principle
- Consulting Work Automated
- Human Consultant / Executive Judgment Still Needed

The app also exports a PowerPoint deck. It is the same deck the React workspace exports as a PDF, as an editable file: a cover, a summary whose claims are the body's page titles, one body page per memo section with its action title and one exhibit, the decisions page, then an appendix. Every body page carries a source line saying what its figures rest on. Text is never shortened; a page too long for the slide continues on a page titled ", cont.".

## Optional Dataset Upload

Users can upload a CSV or XLSX file from the Streamlit sidebar. The dataframe is stored only in `st.session_state`; there is no database or file persistence.

The app profiles the dataset before analysis and sends only metadata and summarized statistics into the workflow, not the full raw dataset. The profile includes shape, columns, inferred types, missing values, duplicate rows, numeric and categorical summaries, detected date columns, sample rows for UI review, data quality notes, and possible analysis suggestions.

If no dataset is uploaded, the app continues to run in text-only consulting mode.

## Analytics Workbench

After a dataset is uploaded and profiled, users can run safe predefined pandas analyses from the Analytics Workbench:

- **Data Exploration**: dataset overview, column profiling, data quality scoring, numeric/categorical/date profiles, business readiness signals, and an executive summary of what analysis is possible next.
- **Segmentation Analysis**: comparison of one numeric or binary metric across one segment dimension, with optional weighting, minimum segment-size controls, attractiveness scoring, top/bottom segment views, interpretation labels, and recommended actions.

The app does not allow arbitrary Python code generated by the LLM. Analyses run only through fixed template functions in `tools/analysis_tools.py`, with required column validation and graceful warnings for weak or invalid inputs.

Saved analysis results are stored in `st.session_state` for the current session. Later phases can use these structured summaries for insight synthesis and presentation support without exposing the full raw dataset to the LLM.

Other analysis templates are intentionally out of scope for the current MVP. The focus is to make exploration and segmentation strong enough for first-pass consulting insight synthesis before adding more analytical modes.

## Demo Mode

The app has two run modes, chosen in the sidebar.

**Demo** replays a run that was executed for real, through the same step-by-step
interface a live run uses. The outputs, tokens, cache hit rate, latency and cost
are all that run's own; nothing is synthesized. It needs no API key and spends
nothing, so a public deployment cannot run up a bill or be taken down by a quota.

**Live** calls the API. It uses the configured key, or a key the visitor pastes
into the sidebar for that session only.

With no key configured and at least one recorded run present, the app starts in
Demo.

### Recording a run

Demo runs are not generated automatically, because a recorded run is a claim
about what the pipeline produces and should be one a human looked at.

```bash
python scripts/record_demo_runs.py --list
python scripts/record_demo_runs.py --case "Retail Expansion"
python scripts/record_demo_runs.py --all --model claude-sonnet-5
```

This is the one script in the repo that spends money: it runs all twelve agents for
real, once per case, and writes `examples/runs/<slug>.run.json`. Set a spend
alert in the Anthropic Console first.

## Evaluation Approach

The app includes a lightweight Evaluation tab after a report is generated.

Users can score the output from 1 to 5 on:

- Clarity
- MECE structure
- Practicality
- Data-backed reasoning
- Executive readiness
- Hallucination risk

Reviewer notes are saved locally to:

```text
eval_outputs/evaluations.json
```

The app also displays a simple historical evaluation table. This creates a practical feedback loop for comparing first-pass output quality across prompts, models, and sample cases.

## Startup Validation

The app runs lightweight startup checks and shows the result in the sidebar under `Health`.

Checks include:

- Required prompt files exist.
- Sample cases are valid JSON with required fields.
- Local runtime folders for logs and evaluations are writable.
- Anthropic API key configuration is visible as a non-secret status check.

The health check does not print API keys or sensitive environment variables.

## How To Use Sample Cases

Sample cases are stored in:

```text
examples/sample_cases.json
```

In the Streamlit app:

1. Open the sample case dropdown.
2. Select a case.
3. Click `Use sample case`.
4. Review or edit the auto-filled fields.
5. Click `Run analysis`.

Included examples cover matcha delivery, insurance app funnel growth, AI telesales quality control, car insurance renewal segmentation, and SME analytics services.
