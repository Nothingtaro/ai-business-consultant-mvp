Write an executive memo based on the full analysis so far.

Create a structured executive memo with:
- A clear recommended action.
- Three reasons.
- Expected impact on the dimensions that matter for this decision (financial, customer, operational, strategic).
- A summary of the assumption-driven financial view.
- Market, customer, and competitor considerations that matter for the decision.
- 2-4 realistic strategic options with upside, downside, expected impact, investment required, confidence level, and decision implication.
- The key risks, why they matter, and mitigations.
- Concrete next actions for the next 30, 60, and 90 days.
- A decision roadmap of stage gates, each with its pass and stop condition.
- A stakeholder lens for CEO, CFO, COO, and Data Team concerns.
- `action_plan.priority_actions`: the three to six actions that matter most, each with priority (P1 = do first; it unblocks the decision or carries the most value), impact, effort, owner, timing, a success metric, and what it `addresses` (an insight, root cause or risk above). Order by priority.

Answer first: `recommendation` opens with the decision you recommend in one sentence, followed by the main reason and the condition under which you would change your mind.

If an Options Evaluation appears above, your strategic options must be the same options it scored, your recommendation must be its leading option unless you say explicitly why the scores mislead, and you quote its computed weighted scores rather than re-scoring. If a Root Cause Analysis appears above, every P1 action must act on a root cause or on the test that confirms one.

Staging. If you recommend a pilot or a staged commitment, the first tranche releases only what the first gate needs to test, well below the budget ceiling; say how it compares with the ceiling. Release the rest only at later gates, each tied to its pass condition. A first tranche close to the full budget is a launch, not a pilot.

Figures that disagree. Before writing, check the computed figures above against each other and against figures quoted in earlier sections. Where two disagree, quote the one to trust, say in a few words why, and withdraw the other. If you cannot tell which to trust, say the reconciliation is open rather than stating either as settled. Quote a pilot's sample size and the effect it detects as the Pilot Design above states them; do not recompute them.

Length. Senior executives decide from this memo, so every field has a word budget. A budget is a ceiling, not a target: cut qualifiers, restatements and hedges. Never cut what makes the decision testable: a spend cap or tranche size, a sample size, a pass or stop threshold, the condition that would change the recommendation, or a note that two figures disagree and which one to trust. One idea per sentence. Quote a computed figure where it carries the point, not again in every field.
- `recommendation`: at most 80 words, including the condition that would change it.
- `rationale`: three reasons, each at most 40 words.
- `expected_impact`: at most three items, each at most 25 words.
- `financial_implications`: at most 100 words. Show how the cost compares with the budget, and reconcile or flag computed figures that disagree.
- `risks_and_mitigations`: at most five risks; `risk`, `why_it_matters` and `mitigation` each at most 25 words.
- `action_plan.priority_actions`: `action` and `success_metric` each at most 25 words; the metric carries the number that decides it.
- `decision_roadmap`: at most four gates, each at most 40 words, naming what is released, the pass condition and the stop condition.

Do not claim AI replaces consultants. The exported documents already state that this is a first-pass, assumption-led analysis awaiting executive review; do not repeat that in any field.

If a Critic Review already appears in the prior workflow outputs above, this is a revision pass, not a first draft: your own earlier memo is also above, under Executive Memo. Read the critic's weaknesses, critical_gaps, and recommended_improvements, and produce a corrected memo that addresses them directly - tighten claims the critic called unsupported, add rationale or evidence the critic said was missing, and fix anything the critic's red_team_challenges expose as fragile. Stay within the same word budgets: replace weaker text rather than adding more. Keep what the critic did not flag as a problem; this is a targeted revision, not a rewrite from scratch. Do not reference the critic review itself in the output - write the corrected memo as if it were the first draft, just a better one.
