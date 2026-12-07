"""The client Markdown export: analysis only, no run notes, no empty
sections, readable headings. Runs over the
recorded example runs, offline."""

from __future__ import annotations

import pytest

from core.demo_runs import load_demo_runs
from utils.markdown_exporter import _sentence_case_headings, _short_title, _table, build_markdown_report

RUNS = load_demo_runs()


@pytest.mark.parametrize("run", RUNS, ids=[run.name for run in RUNS])
def test_the_export_has_no_run_notes_placeholders_or_boilerplate(run):
    markdown = build_markdown_report(run.report)
    for internal in ("Partner Review", "Partner review", "Red Team", "How This Request Was Handled",
                     "Consulting Work Automated", "AI-powered consulting", "Human Consultant"):
        assert internal not in markdown, internal
    assert "Not provided" not in markdown
    assert "No dataset uploaded" not in markdown
    assert markdown.startswith("# ") and "AI Consulting OS" not in markdown.splitlines()[0]


def test_headings_are_sentence_case_and_keep_acronyms():
    out = _sentence_case_headings(
        "## Stakeholder Lens: CEO / CFO / COO / Data Team\n### Highest-Leverage Branches\n## 30 / 60 / 90-Day Execution Plan",
        set(),
    )
    assert out.splitlines() == [
        "## Stakeholder lens: CEO / CFO / COO / data team",
        "### Highest-leverage branches",
        "## 30 / 60 / 90-day execution plan",
    ]
    assert _sentence_case_headings("### Revenue By Segment", {"Revenue By Segment"}) == "### Revenue By Segment"


def test_a_long_decision_question_becomes_a_one_line_title_without_cutting_a_list():
    assert _short_title(
        "Should we launch a delivery-only matcha shop in Bangkok with a 500,000 THB budget, and if so, "
        "should we commit to a full launch or only a 90-day pilot gated on demand and unit economics?"
    ) == "Should we launch a delivery-only matcha shop in Bangkok with a 500,000 THB budget?"
    assert _short_title(
        "Should we keep, modify, or partially reverse the March price increase, given churn in the SMB tier "
        "and the board's margin target for the year?"
    ).startswith("Should we keep, modify, or partially reverse")


def test_a_table_column_empty_in_every_row_is_dropped():
    table = _table(["Case", "Revenue", "Variable cost"], [("Low", "100", "Not provided."), ("High", "200", "Not provided.")])
    assert "Variable cost" not in table and "Not provided" not in table
