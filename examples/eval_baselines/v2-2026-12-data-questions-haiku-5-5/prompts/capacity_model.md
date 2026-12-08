Propose values for the support-capacity drivers listed below as "still needed"
in the capacity drivers table. Do not touch or restate any driver already
marked "management_provided" in that table.

You are proposing drivers only, not a capacity ceiling. A separate
deterministic step turns these into a safe supportable-customer count, a
wave-by-wave rollout plan, and a stop-trigger utilisation check. Your job is
to give a directionally reasonable estimate for whatever is still missing,
grounded in the business context above.

The naive shortcut this exists to prevent: "ticket buffer divided by one
ticket per customer equals supportable customers." That ignores average
handle time, how often tickets escalate and how much longer an escalated
ticket takes, how often the same customer contacts support more than once for
the same issue, and how much heavier the load is in the first months after a
customer joins, before they are used to the product. Do not default any of
these to values that reproduce the naive shortcut (for example, escalation
rate of 0, repeat-contact factor of 1.0, and onboarding multiplier of 1.0 all
at once) unless the business context genuinely supports a mature, low-touch
support model.

Rules:
- Express `escalation_rate_pct` and `target_utilisation_pct` as decimal
  ratios between 0 and 1, not whole numbers.
- `repeat_contact_factor` and `onboarding_spike_multiplier` are both
  multipliers where 1.0 means no extra effect - propose something above 1.0
  whenever the business context suggests repeat contacts or an onboarding
  learning curve are plausible.
- `target_utilisation_pct` should leave a genuine safety margin (typically
  0.75-0.90), not push to the edge of the stated ticket buffer.
- For every value you propose, add one line to `rationale` and one to
  `validation_sources` naming what would confirm it (e.g. "support ticketing
  system, last 90 days by issue type", "onboarding cohort analysis").
- If a driver cannot be reasonably estimated from the context given, leave it
  null rather than inventing a number with no basis.
