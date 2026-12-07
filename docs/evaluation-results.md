# v1 fixed chain vs v2 dynamic orchestration

Model: both on the same model. v1 = `examples\eval_baselines\v1-fixed-chain-haiku-5-5`, v2 = `examples\eval_baselines\v2-routed-haiku-5-5`.

## Complex cases (the six sample cases)

| Case | v1 status | v2 status | v2 mode | Calls v1 / v2 | Cost v1 / v2 | Wall time v1 / v2 | Regression violations v1 / v2 | Judge v1 / v2 |
|---|---|---|---|---|---|---|---|---|
| Delivery-Only Matcha Shop in Bangkok | done | done | full | 14 / 16 | $0.088 / $0.075 | 438s / 253s | 0 / 0 | 2 / 2 |
| Increase Insurance Revenue from Mobile App Funnel | done | done | full | 14 / 16 | $0.083 / $0.083 | 338s / 278s | 0 / 0 | 2 / 2 |
| AI Quality Control for Telesales Calls | done | done | full | 14 / 16 | $0.085 / $0.089 | 348s / 313s | 0 / 0 | 3 / 2 |
| Customer Segmentation for Car Insurance Renewal | done | done | full | 14 / 16 | $0.085 / $0.080 | 363s / 256s | 0 / 0 | 2 / 2 |
| Data Analytics Service for SMEs | failed | done | full | — / 16 | — / $0.080 | — / 277s | — / 0 | — / 2 |
| SaaS Pro-to-Premium Upsell (Reviewed Case) | done | done | full | 14 / 16 | $0.102 / $0.089 | 445s / 338s | 0 / 0 | 2 / 2 |

| Average over completed runs | v1 | v2 | Change |
|---|---:|---:|---:|
| Model calls | 14.0 | 16.0 | +14% |
| Cost (USD) | 0.0883 | 0.0827 | -6% |
| Wall time (s) | 386 | 286 | -26% |
| Input tokens | 392,816 | 354,974 | -10% |
| Regression violations | 0.00 | 0.00 | — |
| Success rate | 5/6 | 6/6 | |
| Judge score (1-5, `claude-haiku-5-5`) | 2.20 | 2.00 | |

## Requests that do not need a full engagement

v1 has no router: every request runs the same chain. v1 figures below are the measured v1 average from the complex cases ($0.088, 386s), an estimate for these requests.

| Request | Intent | Mode | Agents | Cost v2 | Wall v2 | Cost vs v1 | Time vs v1 |
|---|---|---|---|---:|---:|---:|---:|
| SaaS churn benchmark | general_question | single | 1 | $0.0013 | 11s | 2% | 3% |
| Issue tree vs hypothesis tree | general_question | single | 1 | $0.0011 | 9s | 1% | 2% |
| QSR weekly KPIs | general_question | single | 1 | $0.0013 | 11s | 1% | 3% |
| Renewal rate by segment | data_analysis | single | 1 | $0.0030 | 20s | 3% | 5% |
| Data readiness check | data_analysis | single | 1 | $0.0029 | 19s | 3% | 5% |
| Premium by region | data_analysis | single | 1 | $0.0034 | 22s | 4% | 6% |
| Board deck from findings | report_design | selective | 3 | $0.0120 | 85s | 14% | 22% |
| Memo for loyalty pilot | complex_problem | full | 13 | $0.0781 | 260s | 88% | 67% |
| Checkout conversion drop | problem_solving | selective | 7 | $0.0217 | 118s | 25% | 31% |
| Gym morning utilisation | problem_solving | selective | 8 | $0.0279 | 130s | 32% | 34% |
| Pro plan price rise | problem_solving | selective | 7 | $0.0236 | 118s | 27% | 31% |
| Next clinic city | complex_problem | full | 13 | $0.0762 | 257s | 86% | 67% |
| Premium tier launch | complex_problem | full | 13 | $0.0743 | 240s | 84% | 62% |
| Regional expansion | complex_problem | full | 13 | $0.0801 | 267s | 91% | 69% |
| AI call-centre rollout | complex_problem | full | 13 | $0.0733 | 233s | 83% | 60% |

## Routing accuracy

- Exact intent: 18/21
- Acceptable intent: 20/21
- Under-triggered (a required agent missing): 0
- Over-triggered (an excluded agent ran): 1

| Case | Expected | Got | Mode | Missing | Extra |
|---|---|---|---|---|---|
| SaaS churn benchmark | general_question | general_question | single | — | — |
| Issue tree vs hypothesis tree | general_question | general_question | single | — | — |
| QSR weekly KPIs | general_question | general_question | single | — | — |
| Renewal rate by segment | data_analysis | data_analysis | single | — | — |
| Data readiness check | data_analysis | data_analysis | single | — | — |
| Premium by region | data_analysis | data_analysis | single | — | — |
| Board deck from findings | report_design | report_design | selective | — | — |
| Memo for loyalty pilot | report_design | complex_problem | full | — | capacity_model |
| Checkout conversion drop | problem_solving | problem_solving | selective | — | — |
| Gym morning utilisation | problem_solving | problem_solving | selective | — | — |
| Pro plan price rise | problem_solving | complex_problem | full | — | — |
| Next clinic city | problem_solving | complex_problem | full | — | — |
| Premium tier launch | complex_problem | complex_problem | full | — | — |
| Regional expansion | complex_problem | complex_problem | full | — | — |
| AI call-centre rollout | complex_problem | complex_problem | full | — | — |
| Delivery-Only Matcha Shop in Bangkok | complex_problem | complex_problem | full | — | — |
| Increase Insurance Revenue from Mobile App Funnel | complex_problem | complex_problem | full | — | — |
| AI Quality Control for Telesales Calls | complex_problem | complex_problem | full | — | — |
| Customer Segmentation for Car Insurance Renewal | complex_problem | complex_problem | full | — | — |
| Data Analytics Service for SMEs | complex_problem | complex_problem | full | — | — |
| SaaS Pro-to-Premium Upsell (Reviewed Case) | complex_problem | complex_problem | full | — | — |

## Interpretation (added by hand)

**Reliability.** v2 completed 6/6 sample cases and 15/15 routing cases; v1 completed 5/6. The v1 failure ("Data Analytics Service for SMEs") was a memo truncated at 16K tokens. v2 has the truncation retry, and the same case finished.

**Time and cost on complex cases.** In full mode v2 runs 13 agents plus routing and revisions (16 calls against v1's 14), yet it finishes 26% faster (286 s vs 386 s), because independent agents run in parallel layers. It costs 6% less, because each agent reads only the context it declares (10% fewer input tokens).

**Time and cost on everything else.** This is where routing pays:

| Request type | v2 cost vs v1 | v2 time vs v1 |
|---|---|---|
| General questions | 1–2% | 2–3% (about 10 s) |
| Data analysis | 3–4% | 5–6% (about 20 s) |
| Report design | 14% | 22% |
| Problem solving | 25–32% | 31–34% (about 2 min) |

v1 charged every request the full chain.

**Routing accuracy.** Exact intent 18/21, acceptable 20/21, no under-triggering. The misses all route *up*, toward more analysis, which costs money but not answer quality:

- "Memo for loyalty pilot" went to full mode and ran the capacity model.
- "Pro plan price rise" and "Next clinic city" went to complex_problem instead of problem_solving.

The router is not deterministic. "Pro plan price rise" was routed problem_solving in the end-to-end run but complex_problem in the separate routing eval. Treat single-run routing accuracy as ±1 case.

**Judged quality: low and level.** The independent judge (Haiku 5.5, a skeptical-outside-reviewer rubric where 5 means "executive-ready without further work") scored v1 2.20 and v2 2.00 on the complex cases. The difference is one case scoring 3 vs 2, which is noise at n = 5. v2 kept quality level while cutting time and cost. It did not raise judged quality.

**Why the scores are low.** We read the judge's reasons for the v2 matcha case. They are specific, and most are correct:

1. **A real engine bug, now fixed.** Every Haiku full run, in v1 and v2, had a broken pilot design: 3,996 buyers from 4,000 offers, at 99.9% conversion. The model gave conversion as a percentage (3) where the engine expects a fraction (0.03), and the engine silently clamped it to 0.999. `agents/experiment_designer.py::as_fraction` now reads values of 1 or more as percentages and records a note, and the prompt states the unit. Tested in `tests/test_web_research.py`. The recorded runs predate the fix.
2. **Inconsistent units and price basis across sections**, e.g. per-customer monthly price vs per-order AOV, and undefined volume units in the scenario table. This is the next fix: one canonical driver set that every section reads.
3. **Assumption-led figures without sources.** The new opt-in web research step addresses part of this.

**Next measurement.** Re-record the six sample cases after the pilot fix and the units fix, and judge them with a stronger model (Sonnet 5.5) as well as Haiku. A small model judging small-model output understates or overstates in ways we cannot yet separate. Cost: about $0.50 for the Haiku reruns plus about $0.30 for the Sonnet judge, which needs the owner's approval.

## Word budgets (added by hand)

Each field the memo and deck print has a word budget, stated in its prompt. The six sample cases were rerun in full mode on Haiku 5.5 with the budgets and compared with the v2 baseline above. A Sonnet 5.5 judge compared each pair of memos in both orders, told that longer is not better; a case counts as won only when both orders agree.

| | v2 baseline | First budgets | Revised budgets | Staging rules |
|---|---:|---:|---:|---:|
| Printed words per run, memo and deck | 3,752 | 1,880 | 1,864 | 1,756 |
| Memo judge: baseline better | | 5 of 6 | 4 of 6 | 2 of 6 |
| Memo judge: budgeted memo better | | 1 of 6 | 0 of 6 | 2 of 6 |
| Memo judge: tie | | 0 of 6 | 2 of 6 | 2 of 6 |

The judge's reasons were about substance, not length. The longer memos stated which computed figures disagreed and which to trust, sized the pilot, and gave each gate a stop threshold. The revised budgets gave more room to exactly these, and the memo prompt now lists them as never to be cut. The result moved little: one loss fewer, and no win. In the remaining losses, two budgeted memos released most of the budget in the pilot and one made a sample-size error. Those are the model's choices in that run rather than cut text, but six cases give a direction, not a measurement.

The memo prompt then gained two rules, kept within the same budgets. A pilot's first tranche releases only what the first gate tests, well below the ceiling, and the rest is released at later gates. Where two figures disagree, the memo names the one to trust and withdraws the other. Against the same baseline and judge, the budgeted memos now win as often as they lose: 2 wins, 2 losses and 2 ties. The telesales memo won on its staged release (16% of the ceiling first). In the two remaining losses, one memo states figures the brief does not support, such as a restructured cost split. The other puts the whole customer base into its pilot and sets a threshold without showing where it comes from.

