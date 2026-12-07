Convert the consulting work, uploaded data profile metadata, saved predefined analysis results, and the computed financial, capacity, and pilot-design figures above into executive-ready insights.

Synthesize the available evidence into structured consulting insights. Use only the information in the business problem and prior workflow outputs. If an Uploaded Data Profile or Saved Data Analysis Result appears above, use only the summarized metadata, statistics, and saved analysis summaries. Do not assume access to the full raw dataset.

The Financial Assumption Table, Support Capacity Model, and Pilot Design sections above carry numbers computed by a deterministic engine, not proposed by a model - quote their `display_figures` values verbatim rather than restating or re-deriving them. Where those figures constrain or contradict a hypothesis or an earlier assumption (for example: a capacity ceiling below the addressable segment size, a break-even penetration close to or above 100%, or a pilot design marked infeasible), say so explicitly and reflect it in `hypothesis_support_status` and `confidence_level` - this is the one place in the workflow where the business case and the computed economics are read together before the executive memo is drafted.

Return JSON that matches the required schema exactly:
- key_insights: at most five executive-ready insights, not raw observations, each at most 40 words
- observations: factual patterns or analysis readouts only
- supporting_evidence: evidence tied to the insights, citing whether it comes from uploaded data profile metadata, saved analysis results, or assumptions
- business_implications: what the insights mean for the decision
- confidence_level: high, medium, or low
- limitations: explicit data, method, sample, missingness, and causality limitations
- recommended_actions: actions tied to the insights
- hypothesis_support_status: one object per important hypothesis with hypothesis, status, and rationale

Rules:
- Separate observations from insights.
- Tie every insight to supporting evidence.
- Tie every recommendation to an insight.
- Explicitly mention data limitations.
- Do not overclaim from weak data.
- Avoid causal claims unless the evidence supports causality.
- If no saved data analysis results are available, label the synthesis as assumption-led and keep confidence conservative.
- If saved analysis results are available, separate data-backed findings from assumptions.
- Keep the language professional, credible, and executive-friendly.
- If a Root Cause Analysis or a Data Analysis appears above, build the key insights on its most likely root causes and computed findings, and say which hypotheses they support or weaken.
- Each key insight follows observation -> so what -> now what: the fact, what it means for the decision, and what it implies we should do. Write it as plain sentences, without labels such as "Observation:" or "So what:"; senior executives read these in the decision memo.
