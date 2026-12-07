### Growth and funnel (acquisition, conversion, retention, revenue per user)

**Typical decision:** which funnel stage to fix first, and with what intervention.

**Starting issue tree**
- Acquisition: traffic volume by channel / traffic quality / cost per acquisition
- Activation and conversion: stage-by-stage conversion / friction points (pricing page, checkout, onboarding) / device and segment differences
- Monetization: average order value or ARPU / attach and upsell / discount dependence
- Retention: early churn vs late churn / cohort curves / reasons for churn
- External: seasonality / competitor offers / tracking or definition changes

**Common hypotheses to test**
- A single stage explains most of the drop; the rest moved with traffic mix.
- A change in channel mix (cheaper but lower-intent traffic) lowered conversion without any product problem.
- A recent product, price or policy change created friction at a specific step.
- A measurement change (tracking, attribution, definitions) explains part of the movement.

**Core analyses:** funnel by stage and period, decomposition of the change by stage and segment, cohort retention curves, A/B or before-after around known changes, unit economics (CAC vs LTV, payback).

**Data to request:** event-level funnel data with timestamps, channel and campaign tags, cohort tables, release and pricing change log.

**Traps:** averaging across segments that moved differently; optimizing conversion of low-value users; confusing correlation with causation around launches.
