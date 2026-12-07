"""Read-only queries the data analyst can ask for on the uploaded dataset.

The analyst's choice call can list up to `MAX_QUERIES` of these next to its
main analysis (`DataAnalysisChoice.queries`), so a question like "revenue by
month" or "which region has the highest churn" gets a computed answer in the
same two model calls, without a tool loop: the model asks once, Python runs
everything, the model interprets once.

The operations are a fixed whitelist over pandas, never code. Each query is
checked before it runs (columns exist, numeric where a number is needed), and
every outcome, including a rejected query, comes back as a result the model
can read: one bad query never fails the step. The same contract as the Harness
tool registry: validate, then execute, errors as results.
"""

from __future__ import annotations

import warnings
from typing import Any

import pandas as pd

from core.schemas import DataQuery

MAX_QUERIES = 4
MAX_ROWS = 25


def run_queries(dataframe: pd.DataFrame, queries: list[DataQuery]) -> list[dict[str, Any]]:
    results = [run_query(dataframe, query) for query in queries[:MAX_QUERIES]]
    if len(queries) > MAX_QUERIES:
        results.append({
            "operation": "skipped",
            "error": f"{len(queries) - MAX_QUERIES} more queries were asked for; only the first {MAX_QUERIES} ran.",
        })
    return results


def run_query(dataframe: pd.DataFrame, query: DataQuery) -> dict[str, Any]:
    result: dict[str, Any] = {"operation": query.operation, "purpose": query.purpose}
    try:
        frame, filter_note = _filtered(dataframe, query)
        handler = _OPERATIONS[query.operation]
        description, rows = handler(frame, query)
    except QueryError as exc:
        result["error"] = str(exc)
        return result
    result["description"] = description + filter_note
    result["rows"] = _round(rows[:MAX_ROWS])
    if len(rows) > MAX_ROWS:
        result["note"] = f"{len(rows) - MAX_ROWS} more rows not shown."
    return result


class QueryError(ValueError):
    """A query that cannot run as asked; reported back, never raised further."""


def _column(frame: pd.DataFrame, name: str, role: str) -> str:
    if not name:
        raise QueryError(f"This operation needs a {role}.")
    if name not in frame.columns:
        raise QueryError(f"Column {name!r} is not in the dataset.")
    return name


def _numeric(frame: pd.DataFrame, name: str, role: str) -> pd.Series:
    series = pd.to_numeric(frame[_column(frame, name, role)], errors="coerce")
    if series.notna().sum() == 0:
        raise QueryError(f"Column {name!r} has no numeric values.")
    return series


def _filtered(frame: pd.DataFrame, query: DataQuery) -> tuple[pd.DataFrame, str]:
    if not query.filter_column:
        return frame, ""
    column = _column(frame, query.filter_column, "filter column")
    wanted = query.filter_value.strip().lower()
    mask = frame[column].astype(str).str.strip().str.lower() == wanted
    matched = frame[mask]
    if matched.empty:
        raise QueryError(f"No rows where {column} = {query.filter_value!r}.")
    return matched, f" (rows where {column} = {query.filter_value!r}: {len(matched):,})"


def _aggregate(series: pd.Series, how: str):
    if how == "count":
        return int(series.notna().sum())
    return getattr(series, how)()


def _metric(frame: pd.DataFrame, query: DataQuery) -> tuple[pd.Series, str]:
    """The series to aggregate, and its label. `count` counts rows when no
    metric column is named."""
    if query.aggregation == "count" and not query.metric_column:
        return pd.Series(1, index=frame.index), "row count"
    series = _numeric(frame, query.metric_column, "numeric metric column")
    return series, f"{query.aggregation} of {query.metric_column}"


def _op_aggregate(frame: pd.DataFrame, query: DataQuery):
    series, label = _metric(frame, query)
    return label, [{"value": _aggregate(series, query.aggregation), "rows": len(frame)}]


def _op_group_aggregate(frame: pd.DataFrame, query: DataQuery):
    group = _column(frame, query.group_column, "group column")
    series, label = _metric(frame, query)
    grouped = series.groupby(frame[group].astype(str), dropna=False)
    values = grouped.agg(query.aggregation if query.aggregation != "count" else "count")
    counts = grouped.size()
    ordered = values.sort_values(ascending=False)
    limit = _limit(query)
    rows = [{group: key, "value": value, "rows": int(counts[key])} for key, value in ordered.items()]
    shown = f"top {limit} of {len(ordered)}" if len(ordered) > limit else f"all {len(ordered)}"
    return f"{label} by {group}, highest first ({shown} groups)", rows[:limit]


def _op_time_trend(frame: pd.DataFrame, query: DataQuery):
    date_column = _column(frame, query.date_column, "date column")
    with warnings.catch_warnings():  # mixed formats parse one by one; that is expected here
        warnings.simplefilter("ignore", UserWarning)
        dates = pd.to_datetime(frame[date_column], errors="coerce")
    if dates.notna().sum() == 0:
        raise QueryError(f"Column {date_column!r} has no readable dates.")
    series, label = _metric(frame, query)
    freq = {"day": "D", "week": "W", "month": "M", "quarter": "Q", "year": "Y"}[query.period]
    periods = dates.dt.to_period(freq)
    valid = periods.notna()
    grouped = series[valid].groupby(periods[valid])
    values = grouped.agg(query.aggregation if query.aggregation != "count" else "count").sort_index()
    counts = grouped.size()
    rows = [{"period": str(period), "value": value, "rows": int(counts[period])} for period, value in values.items()]
    limit = _limit(query, default=12)
    skipped = int((~valid).sum())
    note = f", {skipped:,} rows without a date left out" if skipped else ""
    return f"{label} per {query.period} by {date_column}, latest {min(limit, len(rows))} periods{note}", rows[-limit:]


def _op_correlation(frame: pd.DataFrame, query: DataQuery):
    first = _numeric(frame, query.metric_column, "numeric metric column")
    second = _numeric(frame, query.second_column, "second numeric column")
    pairs = pd.concat([first, second], axis=1).dropna()
    if len(pairs) < 3:
        raise QueryError("Fewer than 3 rows have both values.")
    r = float(pairs.iloc[:, 0].corr(pairs.iloc[:, 1]))
    return (
        f"Pearson correlation of {query.metric_column} and {query.second_column} (association, not causation)",
        [{"r": r, "rows": len(pairs)}],
    )


def _op_distribution(frame: pd.DataFrame, query: DataQuery):
    column = _column(frame, query.metric_column, "column")
    numeric = pd.to_numeric(frame[column], errors="coerce")
    if numeric.notna().sum() >= max(1, 0.8 * frame[column].notna().sum()):
        values = numeric.dropna()
        quantiles = values.quantile([0.1, 0.25, 0.5, 0.75, 0.9])
        return f"Distribution of {column}", [{
            "rows": len(values), "mean": values.mean(), "std": values.std(), "min": values.min(),
            "p10": quantiles[0.1], "p25": quantiles[0.25], "median": quantiles[0.5],
            "p75": quantiles[0.75], "p90": quantiles[0.9], "max": values.max(),
        }]
    counts = frame[column].astype(str).value_counts()
    total = int(counts.sum())
    rows = [{column: key, "rows": int(n), "share": n / total} for key, n in counts.items()]
    return f"Most common values of {column} ({len(counts)} distinct)", rows[: _limit(query)]


def _limit(query: DataQuery, default: int = 10) -> int:
    value = query.limit or default
    return max(1, min(int(value), MAX_ROWS))


def _round(value):
    """Three decimals at most: the model quotes what it is given, and
    0.7735849056603774 reads as more certain than the data supports."""
    if hasattr(value, "item") and not isinstance(value, (str, bytes)):  # numpy scalars, to plain JSON types
        return _round(value.item())
    if isinstance(value, float):
        if value != value:  # NaN, e.g. a mean over an empty group
            return None
        return round(value, 3) if abs(value) < 100 else round(value, 1)
    if isinstance(value, dict):
        return {str(key): _round(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_round(item) for item in value]
    return value


_OPERATIONS = {
    "aggregate": _op_aggregate,
    "group_aggregate": _op_group_aggregate,
    "time_trend": _op_time_trend,
    "correlation": _op_correlation,
    "distribution": _op_distribution,
}
