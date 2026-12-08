Propose two separate experiment intents for validating this decision: a
commercial smoke test and a controlled product beta. Do not combine them into
one test - that combination is exactly what produces an inconsistent pilot
design (a small sample expected to deliver both a large customer count and a
statistically reliable read on price).

You are proposing intent only: target customers, expected conversion, offers
available, price arms if relevant, the commitment mechanism, and the primary
metric. Do not state sample size, statistical power, or whether the design is
feasible - a separate deterministic step computes all of that from what you
propose, and will reject a plan whose offers and target customers do not
agree with the conversion rate you state.

**Commercial smoke test**
- Purpose: read genuine demand at scale, cheaply, with a binding signal.
- Offer to the largest feasible share of the addressable segment (not a small
  sub-sample), because the objective is a demand read, not a support
  ceiling test.
- Require a binding commitment mechanism: a paid reservation, a deposit, or
  a signed letter of intent - not just an expressed interest click.
- If you propose more than one price point, keep the arm count small (two or
  three) and expect the offer population above to be split across them.
- Give `expected_conversion_pct` (and any arm's) as a fraction between 0 and
  1: 0.03 means 3%.
- Keep `target_customers` consistent with your own `expected_conversion_pct`
  and `offers_available`: target_customers should be approximately
  offers_available x expected_conversion_pct, not a separately chosen number.

**Product beta**
- Purpose: measure real usage, quality, and support load with an active
  cohort, not a demand signal.
- This cohort must be small enough for the support team to serve safely
  during onboarding - do not propose more customers than the business context
  suggests the support team can currently absorb.
- Primary metric should be operational (support hours per customer, task
  completion, willingness to renew), not conversion.

For each intent, give:
- `hypothesis_under_test`: one sentence, the specific claim this test can
  falsify.
- `commitment_mechanism` and `primary_metric` as short phrases.
- Arms only for the smoke test if price is genuinely being tested; the beta
  test normally needs no arms.

Leave `offers_allocated` and `expected_buyers` on each arm at their defaults -
those are computed downstream, not proposed here.
