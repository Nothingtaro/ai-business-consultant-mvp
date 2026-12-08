Choose the one analysis of the uploaded dataset that best answers the request above. Python will run it; you only choose.

Available analyses:
- `eda`: profile the whole dataset - data quality, distributions, notable values, readiness for analysis. Use when the request is broad ("what does this data tell us"), when data quality is in doubt, or when no clear segment and metric are named or implied.
- `segmentation`: compare one numeric metric across the groups of one categorical column. Use when the request asks which group performs better or worse. Set `segment_column` (categorical) and `metric_column` (numeric); `weight_column` is optional (a numeric column such as customer count to weight by).

Use column names exactly as they appear in the Uploaded Data Profile. If the columns you would need do not exist, choose `eda`. Explain the choice in `rationale` in one sentence.

`queries` (at most 4): read-only queries for specific numbers the request asks for that the main analysis would not produce. Leave it empty when the main analysis already answers the request. Each query has an `operation`:
- `aggregate`: one total, average, median, count, min or max of `metric_column` (with `aggregation`).
- `group_aggregate`: the same, per group of `group_column`, highest first; `limit` caps the groups shown.
- `time_trend`: the same, per `period` (day, week, month, quarter, year) of `date_column`; `limit` is the number of latest periods.
- `correlation`: how `metric_column` and `second_column` move together (association only).
- `distribution`: spread of a numeric `metric_column`, or the most common values of a categorical one.

Any query can keep only rows where `filter_column` equals `filter_value`. With `aggregation` = `count` and no `metric_column`, rows are counted. Use exact column names from the profile; a query naming a missing column is reported back as not run. Python computes every number; you only choose. Say what each query answers in `purpose`.

Fill in every field. Write an empty string for a column or value you do not use (for `eda`, the segment, metric and weight columns are empty). In a query, keep `aggregation` at `sum`, `period` at `month` and `limit` at 10 when they do not matter.
