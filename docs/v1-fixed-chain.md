# v1 fixed chain

The v1 chain runs all twelve agents in a fixed order for every request. It is the A/B reference the routed v2 workspace is measured against ([results](evaluation-results.md)). It has no user interface: it runs from the scripts below. Every agent, engine and guard is shared with v2.

The entry point is `core/workflow.py::run_consulting_workflow`.

## The twelve steps

The workflow runs in sequence. Each step receives the original business input and every earlier step's output.

1. **Problem Framing** creates a decision question, SCQ framing, success criteria and key unknowns.
2. **Issue Tree** structures the problem into MECE branches and high-leverage questions.
3. **Hypotheses** proposes testable hypotheses, a hypothesis tree, evidence needs and decision impact.
4. **Analytics Plan** translates hypotheses into analytical questions, metrics, data fields, methods, expected outputs, priorities and limitations.
5. **Analysis Plan** defines the consulting workstreams, data requests, evidence register, methods, owners and timing.
6. **Financial Assumptions** proposes drivers only (price, margin, churn, conversion, cost). `core/financial_engine.py` computes the 18-month monthly cohort model, break-even customers, payback month and cumulative cash from those drivers.
7. **Support Capacity Model** proposes handle-time, escalation, repeat-contact and onboarding-spike drivers. `core/capacity_model.py` computes the supportable-customer ceilings and a wave-by-wave rollout plan.
8. **Pilot Design** proposes a commercial smoke test and a controlled product beta as separate designs. `core/experiment_design.py` computes required offers, sample size per arm, statistical power and feasibility, and can mark either design infeasible.
9. **Insight Synthesis** turns the work so far, the uploaded data profile, saved analysis results and the three engines' figures into insights with a stated confidence level. It runs after the engines so it can check the business case against computed numbers.
10. **Executive Memo** drafts the recommendation, rationale, strategic options, expected impact, risks, mitigations and next steps.
11. **Deck Outline** turns the recommendation into a Pyramid Principle storyline.
12. **Critic Review** scores the work on clarity, MECE quality, hypothesis strength, practicality, financial logic, missing assumptions, hallucination risk and executive readiness, and adds red-team objections.

If the critic scores the work below 4 out of 5, or lists any `critical_gaps`, the chain runs one revision pass. The Executive Memo agent runs again with the critic's review in its context, then the Deck Outline agent runs again to match the revised memo. There is exactly one attempt per step: a run that still scores low after the revision is not revised again. The two extra calls appear as `executive_memo_revision` and `deck_outline_revision` in the run's cost breakdown.

## How numbers are produced

Steps 6 to 8 follow one rule: the model proposes drivers, and Python computes the numbers. No revenue, margin, break-even, cash-flow, capacity ceiling or sample-size figure in the report comes from model prose.

Each driver carries a label:

- `management_provided`: supplied in the request's economics block.
- `computed`: derived from other locked drivers.
- `assumption`: proposed by the model, and shown in the report with reduced precision and an "illustrative" label.

The arithmetic lives in `core/financial_engine.py`, `core/capacity_model.py` and `core/experiment_design.py`. The agents' output contracts (`FinancialDriverDraft`, `CapacityDriverDraft`, `ExperimentDesignerDraft`) have no field for a computed figure, so the model cannot fill one in.

## Running the chain

Recording a run calls the API and spends money: all twelve agents run once per case. Set a spend alert in the Anthropic Console first.

```bash
python scripts/record_demo_runs.py --list
python scripts/record_demo_runs.py --case "Retail Expansion" --out eval_outputs/v1
python scripts/record_demo_runs.py --all --model claude-haiku-5-5 --out eval_outputs/v1
```

Each case is written as `<slug>.run.json` with the tokens, latency and cost the API reported. Pass `--out`: the default directory is `examples/runs/`, which holds the recorded v2 examples the workspace replays.

Comparing a v1 directory with a v2 directory needs no API key unless a judge model is named. Always pass `--out`: the default overwrites `docs/evaluation-results.md`.

```bash
python scripts/run_v2_eval.py compare --out eval_outputs/compare.md \
  --v1 examples/eval_baselines/v1-fixed-chain-haiku-5-5 \
  --v2 examples/eval_baselines/v2-routed-haiku-5-5 \
  --routing-runs examples/eval_baselines/v2-routing-cases-haiku-5-5
```

The sample cases are in `examples/sample_cases.json`.
