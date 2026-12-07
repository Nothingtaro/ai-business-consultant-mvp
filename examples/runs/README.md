Recorded runs replayed by the workspace's "Recorded examples" and the
Streamlit demo mode, at no cost.

Each file is `<case-slug>.run.json`: one real v2 execution on
`claude-haiku-5-5`, copied unchanged from `examples/eval_baselines/`, with the
routing decision, plan, tokens, latency and cost the API reported. They cover
each execution mode: a direct answer (SaaS churn benchmark), a data readout
(Renewal rate by segment), selective plans (Board deck from findings,
Checkout conversion drop, Gym morning utilisation) and the full engagement
(Delivery-only matcha shop). Nothing here is written by hand.
