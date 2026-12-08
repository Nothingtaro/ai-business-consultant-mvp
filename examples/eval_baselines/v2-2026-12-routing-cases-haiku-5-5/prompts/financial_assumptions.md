Propose values for the financial drivers listed below as "still needed" in the
economics drivers table. Do not touch or restate any driver already marked
"management_provided" or "computed" in that table - those are locked and any
value you propose for them will be discarded.

You are proposing drivers only. Do not compute revenue, margin, break-even,
cash flow, or any other derived figure - a separate deterministic step does
that arithmetic from the drivers you and the user together provide. Your job
is narrower and more important: give a directionally reasonable, explicitly
labeled starting point for whatever is still missing, and say what evidence
would validate or correct it.

Rules:
- Express every percentage as a decimal ratio between 0 and 1 (0.82 for 82%),
  matching the table's own convention. Do not use whole numbers for these
  fields.
- If the revenue basis is an upgrade from an existing price, propose
  `price_per_customer_month` as the incremental delta the customer would pay,
  not the full new price - check whether `baseline_price_per_month` is already
  locked before assuming this is a new-customer sale.
- For every value you propose, add one line to `rationale` explaining the
  basis for the number, and one line to `validation_sources` naming the data
  or measurement that would confirm or correct it (e.g. "billing system churn
  report", "support ticketing system, last 90 days", "sales team's own
  conversion tracking").
- If a driver cannot be reasonably estimated from the business context given,
  leave it null rather than inventing a number with no basis.
- Keep the ramp and cost drivers internally consistent with the business
  context: a pilot constrained to 90 days should not carry a 12-month ramp; a
  budget-constrained launch should not carry an unbounded marketing spend.
