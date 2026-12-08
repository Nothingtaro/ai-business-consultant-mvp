# Evaluation results

Measured in December 2026 on Claude Haiku 5.5, with the prompts in the repository today. The workspace ran 22 requests end to end, routed as a visitor's request would be: the six sample engagements, and 16 routing cases that cover chat replies, general questions, questions about an uploaded table, a deck request, diagnostic problems and a company in distress. All 22 completed.

The runs, the prompts they were made with, the judge's verdicts and the routing results are committed in `examples/eval_baselines/v2-2026-12-haiku-5-5/` and `examples/eval_baselines/v2-2026-12-routing-cases-haiku-5-5/`. The tables below are rebuilt from them without an API key:

```bash
python scripts/run_v2_eval.py summary examples/eval_baselines/v2-2026-12-haiku-5-5 \
  examples/eval_baselines/v2-2026-12-routing-cases-haiku-5-5 \
  --routing-results examples/eval_baselines/v2-2026-12-routing-cases-haiku-5-5/routing_results.json
```

Recording them cost about $0.48: $0.25 for the six engagements, $0.21 for the routing cases and $0.02 for the routing check. The judge's calls are not included.

## By request type

| Intent | Plan | Runs | Agents | Cost per run | Time per run |
|---|---|---:|---:|---:|---:|
| conversation | single | 2 | 1 | $0.0007 ($0.0007–$0.0008) | 5 s (4 s–5 s) |
| general_question | single | 3 | 1 | $0.0015 ($0.0012–$0.0016) | 11 s (9 s–14 s) |
| data_analysis | single | 3 | 1 | $0.0032 ($0.0031–$0.0033) | 78 s (77 s–79 s) |
| report_design | selective | 1 | 3 | $0.0157 | 112 s |
| problem_solving | selective | 8 | 8 (7–9) | $0.0237 ($0.0198–$0.0266) | 129 s (116 s–143 s) |
| complex_problem | full | 5 | 11 (9–12) | $0.0479 ($0.0402–$0.0550) | 222 s (186 s–269 s) |

22 of 22 runs completed. Data questions have since been fixed and now take 15 to 19 seconds (see "Reading the results").

## Runs

| Case | Intent | Plan | Agents | Calls | Cost | Time | Judge |
|---|---|---|---:|---:|---:|---:|---:|
| Greeting | conversation | single | 1 | 2 | $0.0008 | 5 s | — |
| Off-topic coding request | conversation | single | 1 | 2 | $0.0007 | 4 s | — |
| Issue tree vs hypothesis tree | general_question | single | 1 | 2 | $0.0012 | 9 s | — |
| QSR weekly KPIs | general_question | single | 1 | 2 | $0.0016 | 11 s | — |
| SaaS churn benchmark | general_question | single | 1 | 2 | $0.0016 | 14 s | — |
| Data readiness check | data_analysis | single | 1 | 2 | $0.0032 | 79 s | — |
| Premium by region | data_analysis | single | 1 | 2 | $0.0033 | 77 s | — |
| Renewal rate by segment | data_analysis | single | 1 | 2 | $0.0031 | 79 s | — |
| Board deck from findings | report_design | selective | 3 | 4 | $0.0157 | 112 s | — |
| Checkout conversion drop | problem_solving | selective | 7 | 8 | $0.0198 | 122 s | — |
| Customer Segmentation for Car Insurance Renewal | problem_solving | selective | 9 | 10 | $0.0255 | 127 s | 3 |
| Delivery-Only Matcha Shop in Bangkok | problem_solving | selective | 9 | 10 | $0.0266 | 134 s | 2 |
| Gym morning utilisation | problem_solving | selective | 8 | 9 | $0.0246 | 138 s | — |
| Memo for loyalty pilot | problem_solving | selective | 9 | 10 | $0.0262 | 130 s | — |
| Next clinic city | problem_solving | selective | 7 | 8 | $0.0242 | 143 s | — |
| Price test pilot design | problem_solving | selective | 8 | 9 | $0.0220 | 122 s | — |
| Pro plan price rise | problem_solving | selective | 7 | 8 | $0.0210 | 116 s | — |
| AI Quality Control for Telesales Calls | complex_problem | full | 12 | 14 | $0.0441 | 186 s | 2 |
| Data Analytics Service for SMEs | complex_problem | full | 12 | 14 | $0.0508 | 228 s | 2 |
| Increase Insurance Revenue from Mobile App Funnel | complex_problem | full | 12 | 14 | $0.0497 | 216 s | 2 |
| Retail chain in distress | complex_problem | full | 9 | 11 | $0.0402 | 210 s | — |
| SaaS Pro-to-Premium Upsell (Reviewed Case) | complex_problem | full | 12 | 14 | $0.0550 | 269 s | 2 |

Judge: mean 2.17 over 6 reports, on a 1-5 scale where 5 means executive-ready without further work.

## Routing accuracy

- Exact intent: 23 of 25
- Acceptable intent: 25 of 25
- Under-triggered (a required agent missing): 0
- Over-triggered (an excluded agent ran): 2

| Case | Expected | Got | Plan | Missing | Extra |
|---|---|---|---|---|---|
| Greeting | conversation | conversation | single | — | — |
| Off-topic coding request | conversation | conversation | single | — | — |
| SaaS churn benchmark | general_question | general_question | single | — | — |
| Issue tree vs hypothesis tree | general_question | general_question | single | — | — |
| QSR weekly KPIs | general_question | general_question | single | — | — |
| Renewal rate by segment | data_analysis | data_analysis | single | — | — |
| Data readiness check | data_analysis | data_analysis | single | — | — |
| Premium by region | data_analysis | data_analysis | single | — | — |
| Board deck from findings | report_design | report_design | selective | — | — |
| Memo for loyalty pilot | report_design | problem_solving | selective | — | capacity_model |
| Checkout conversion drop | problem_solving | problem_solving | selective | — | — |
| Gym morning utilisation | problem_solving | problem_solving | selective | — | — |
| Pro plan price rise | problem_solving | problem_solving | selective | — | — |
| Price test pilot design | problem_solving | problem_solving | selective | — | capacity_model |
| Next clinic city | problem_solving | problem_solving | selective | — | — |
| Premium tier launch | complex_problem | complex_problem | full | — | — |
| Regional expansion | complex_problem | complex_problem | full | — | — |
| AI call-centre rollout | complex_problem | complex_problem | full | — | — |
| Retail chain in distress | complex_problem | complex_problem | full | — | — |
| Delivery-Only Matcha Shop in Bangkok | complex_problem | complex_problem | full | — | — |
| Increase Insurance Revenue from Mobile App Funnel | complex_problem | complex_problem | full | — | — |
| AI Quality Control for Telesales Calls | complex_problem | complex_problem | full | — | — |
| Customer Segmentation for Car Insurance Renewal | complex_problem | problem_solving | selective | — | — |
| Data Analytics Service for SMEs | complex_problem | complex_problem | full | — | — |
| SaaS Pro-to-Premium Upsell (Reviewed Case) | complex_problem | complex_problem | full | — | — |

## Reading the results (added by hand)

**What routing buys.** A chat reply or a general question runs one agent and costs under $0.002, in 4 to 14 seconds. A question about an uploaded table runs one agent for about $0.003, in 15 to 19 seconds since the fix below. A diagnostic problem runs 7 to 9 agents for about $0.024 in about 2 minutes. A complex decision runs 9 to 12 agents for about $0.05 in 3 to 4.5 minutes. No complex run here wrote a deck: the deck is written when the request asks for slides or the user picks Full mode. The one deck request ran 3 agents in 112 seconds for $0.016.

**Data questions were slow, and are now fixed.** In the tables above, a question about an uploaded table costs $0.003 but takes about 78 seconds. The analysis itself runs in Python in milliseconds. The time was in the model call that picks the analysis: 66 seconds for about 270 output tokens, against 12 seconds for the call that writes the interpretation. That call's output schema had 15 optional fields, and each optional field makes the structured-output grammar larger. The schema now lists every field as required and the model sends the defaults itself. The three data cases were run again after the change:

| Case | Before | After | Cost after |
|---|---:|---:|---:|
| Data readiness check | 79 s | 15 s | $0.0028 |
| Premium by region | 77 s | 19 s | $0.0030 |
| Renewal rate by segment | 79 s | 19 s | $0.0027 |

Each run chose the same analysis on the same columns as before, and the headlines report the same figures. In the readiness check the model added four extra queries. One named no column and was reported back as not run, as designed. These runs are in `examples/eval_baselines/v2-2026-12-data-questions-haiku-5-5/` (`python scripts/run_v2_eval.py summary` on that folder rebuilds the figures); they cost $0.009.

**Routing.** The router chose an acceptable intent for all 25 cases and the expected one for 23, and it never left out a required agent. Twice it added the capacity model where it was not needed, which costs money, not answer quality. It is not deterministic. The car-insurance engagement was routed as a problem-solving request both in the routing check and in its run. The matcha-shop engagement was routed as complex in the routing check and as problem solving in its run. Their problem-solving plans had no critic, so these two memos were neither reviewed nor revised. The regression check reports each as a missing critic review; that is the plan working as designed, not a failed step.

**Quality is the weak point.** The judge, Haiku 5.5 with a skeptical-reviewer rubric where 5 means executive-ready without further work, scored five of the six reports 2 and one 3, a mean of 2.17. It is the same model that wrote the reports, so its scores are useful for comparing runs, not as absolute grades. Its reasons agree across all six reports:

1. **Figures that disagree between sections.** A break-even stated one way in the summary and another in the model, or a pilot cap that differs from the pilot's cost. The engines compute each figure once. The disagreement comes from prose that restates or re-derives them, and this is the next quality fix.
2. **An unsettled cost basis.** Whether a fixed cost covers the pilot or the whole horizon is left open, and the recommendation depends on it.
3. **Inputs the brief does not contain.** No validated price, baseline or cost ledger. A person has to supply these; the memo marks them as assumptions.

Not measured in this round: Full mode with a deck, and a judge other than Haiku 5.5.

## Before routing

The first version ran a fixed chain of 12 agents on every request. On the same six sample engagements, recorded earlier on Haiku 5.5, it averaged $0.088 and 386 seconds a run, and a one-line question cost as much as an engagement. It is kept as an A/B reference ([v1-fixed-chain.md](v1-fixed-chain.md)), with its runs in `examples/eval_baselines/v1-fixed-chain-haiku-5-5/`.

## Word budgets (added by hand)

Each field the memo and deck print has a word budget, stated in its prompt. The six sample cases were rerun in full mode on Haiku 5.5 with the budgets and compared with an earlier recording made without them (`examples/eval_baselines/v2-routed-haiku-5-5/`). A Sonnet 5.5 judge compared each pair of memos in both orders, told that longer is not better; a case counts as won only when both orders agree.

| | v2 baseline | First budgets | Revised budgets | Staging rules |
|---|---:|---:|---:|---:|
| Printed words per run, memo and deck | 3,752 | 1,880 | 1,864 | 1,756 |
| Memo judge: baseline better | | 5 of 6 | 4 of 6 | 2 of 6 |
| Memo judge: budgeted memo better | | 1 of 6 | 0 of 6 | 2 of 6 |
| Memo judge: tie | | 0 of 6 | 2 of 6 | 2 of 6 |

The judge's reasons were about substance, not length. The longer memos stated which computed figures disagreed and which to trust, sized the pilot, and gave each gate a stop threshold. The revised budgets gave more room to exactly these, and the memo prompt now lists them as never to be cut. The result moved little: one loss fewer, and no win. In the remaining losses, two budgeted memos released most of the budget in the pilot and one made a sample-size error. Those are the model's choices in that run rather than cut text, but six cases give a direction, not a measurement.

The memo prompt then gained two rules, kept within the same budgets. A pilot's first tranche releases only what the first gate tests, well below the ceiling, and the rest is released at later gates. Where two figures disagree, the memo names the one to trust and withdraws the other. Against the same baseline and judge, the budgeted memos now win as often as they lose: 2 wins, 2 losses and 2 ties. The telesales memo won on its staged release (16% of the ceiling first). In the two remaining losses, one memo states figures the brief does not support, such as a restructured cost split. The other puts the whole customer base into its pilot and sets a threshold without showing where it comes from.
