Evaluate the strategic options for the decision above against explicit, weighted criteria. Python computes the weighted totals and the ranking from your scores; you supply the judgment.

- `criteria`: three to six criteria that reflect what the decision-maker actually values, drawn from the success criteria and constraints above (for example value created, payback or cash at risk, feasibility with current capacity, risk, strategic fit, speed to impact). Give each a `name` of at most 5 words, a `weight_pct` (they should sum to about 100) and a one-line `rationale` for the weight. The names head the columns of the options table, so keep them short.
- `options`: three to five genuinely distinct options. Always include the status quo as one option with `is_do_nothing: true`, so every option is compared with not acting. Include a staged or pilot option where the evidence is uncertain.
- `option`: a short name an executive can say aloud, at most 8 words, such as "Staged pilot below the budget ceiling". Put what the option involves in `description`.
- For every option, score every criterion from 1 (poor) to 5 (strong), using the criterion name exactly as written, with a one-line `rationale` that points to the evidence above - computed figures, capacity limits, pilot feasibility, root causes. Score the do-nothing option honestly: it is often strong on risk and weak on value.
- `key_risk`: the main way each option could fail.
- `decisive_tradeoff`: one sentence naming the trade-off the decision really turns on, at most 30 words.

Do not write a total score or a rank. Where the Financial Assumption Table, Support Capacity Model or Pilot Design above computed a figure, base the relevant score on that figure and quote it in the rationale.
