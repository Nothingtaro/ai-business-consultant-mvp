"""Provenance labelling for every number that can reach an executive deliverable.

The financial and operational engines (Phase 1+) must never let a figure appear
without a label saying whether a human supplied it, an engine computed it, or an
LLM assumed it. `SourcedValue` is that label. Precision follows provenance: an
assumption-derived figure is rounded harder and marked illustrative, while a
management-provided or computed figure keeps full precision. This is the
mechanism behind Priority Fix 7 in `consulting_report_review.md` ("remove
unsupported precision or label it clearly as illustrative").
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

Provenance = Literal["management_provided", "computed", "assumption", "uploaded_data"]

# Ordered worst-to-best is not what this is: `_RANK` orders provenance by how
# much it should be trusted, so `worst_provenance` can take the minimum.
_RANK: dict[str, int] = {
    "assumption": 0,
    "computed": 1,
    "uploaded_data": 2,
    "management_provided": 3,
}

_SIGNIFICANT_DIGITS: dict[str, int] = {
    "assumption": 2,
    "computed": 3,
    "uploaded_data": 4,
    "management_provided": 4,
}


class SourcedValue(BaseModel):
    """One number, with enough context to trace it and to round it honestly."""

    value: float | None
    unit: str
    provenance: Provenance
    source_note: str = ""
    confidence: Literal["high", "medium", "low"] = "medium"


def worst_provenance(*values: SourcedValue) -> Provenance:
    """The provenance of a figure derived from several sourced inputs is the
    weakest link, never the strongest. A computed break-even that consumes one
    assumption and three management-provided drivers is itself an assumption."""
    if not values:
        return "assumption"
    return min((value.provenance for value in values), key=lambda item: _RANK[item])


def significant_digits_for(provenance: Provenance) -> int:
    return _SIGNIFICANT_DIGITS[provenance]


def round_to_significant_digits(value: float, digits: int) -> float:
    if value == 0:
        return 0.0
    from math import floor, log10

    magnitude = floor(log10(abs(value)))
    factor = 10 ** (digits - 1 - magnitude)
    return round(value * factor) / factor


def format_sourced(value: SourcedValue, *, is_ratio: bool = False) -> str:
    """Render one `SourcedValue` the way it should appear in an executive
    deliverable: assumption-derived figures are rounded harder and flagged."""
    if value.value is None:
        return "Not provided."

    digits = significant_digits_for(value.provenance)
    rounded = round_to_significant_digits(value.value, digits)

    if is_ratio:
        text = f"{rounded * 100:.1f}%"
    elif float(rounded).is_integer():
        text = f"{rounded:,.0f}"
    else:
        text = f"{rounded:,.2f}"

    if value.unit and not is_ratio:
        text = f"{text} {value.unit}".strip()

    if value.provenance == "assumption":
        return f"≈{text} (illustrative)"
    if value.provenance == "computed":
        return f"{text} (computed)"
    return text
