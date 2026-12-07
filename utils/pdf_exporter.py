"""The decision memo as a PDF: the portrait companion to the deck.

Its shape follows how strategy firms write a decision down:
- a cover with the answer as title, a status word and a note on how the
  memo may be used, how it was made and how to read its figures;
- a summary page that stands alone: the answer, then the body's section
  headings in order with what follows from each, the key figures in the
  margin and the decisions requested;
- a short body that argues it: findings, economics, options,
  recommendation, risks, next steps, headed by the deck storyline's action
  titles so the memo and the deck make the same argument;
- lettered appendices: the decision's context, assumptions, the full
  action plan, hypotheses, the problem structure, data and sources.
The analyst's working papers (evidence register, analytics plan, data
requests) are not in the memo; the Markdown export still carries them.
Run notes (which agents ran, the critic's score) stay out of both.
The status, stickers and use note are not boilerplate: they say in writing
what a presenter would say in the room.

Numbers are the engines' own display strings. A figure marked "(illustrative)"
is drawn with a dashed underline, as in the workspace; exhibits built on such
figures carry an "Illustrative" sticker, and the use note says what both mean.

Rendering has two stages so most of it is testable without native libraries:
`report_context` builds plain data, `build_report_html` lays it out with a
Jinja2 template (autoescaped: every agent string is data, never markup), and
`build_pdf_report` renders that HTML with WeasyPrint. WeasyPrint loads only
the template's own fonts: its URL fetcher refuses anything that is not a
`data:` URI or a file under `assets/report/`, and stops the render if asked
for one.
"""

from __future__ import annotations

import math
import mimetypes
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from urllib.request import url2pathname

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup, escape

from core.schemas import FinalConsultingReport, FinancialModel, ScenarioSet
from utils.markdown_exporter import _short_title

ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets" / "report"

ILLUSTRATIVE = "(illustrative)"
PRODUCT = "AI Consulting OS"
# No person reviews a run before export yet, so every memo goes out as a draft.
STATUS = "Draft for discussion"
THAI = re.compile("[฀-๿]")
_TRAILING_ZERO_CENTS = re.compile(r"(\d{1,3}(?:,\d{3})+)\.00\b")

DRIVER_LABELS = {
    "price_per_customer_month": "Price per customer per month",
    "baseline_price_per_month": "Current price per month",
    "addressable_customers": "Addressable customers",
    "gross_margin_pct": "Gross margin",
    "monthly_churn_pct": "Monthly churn",
    "ramp.ramp_months": "Months to full ramp",
    "ramp.conversion_pct": "Conversion rate",
    "ramp.offers_per_month": "Offers made per month",
    "ramp.steady_state_customers": "Steady-state customers",
    "costs.one_off_investment": "One-off investment",
    "costs.investment_spread_months": "Months the investment is spread over",
    "costs.monthly_fixed_cost": "Monthly fixed cost",
    "costs.marketing_spend_total": "Marketing spend",
    "costs.marketing_spread_months": "Months marketing is spread over",
    "costs.variable_cost_per_customer_month": "Variable cost per customer per month",
    "costs.budget_ceiling": "Budget ceiling",
}

HYPOTHESIS_STATUS = {
    "supported": "Supported",
    "partially_supported": "Partly supported",
    "not_supported": "Not supported",
    "inconclusive": "Untested",
}


class PdfUnavailableError(RuntimeError):
    """WeasyPrint or the native text libraries it needs (Pango) cannot load."""


class PdfResourceError(RuntimeError):
    """The HTML asked for a resource outside the report's assets. WeasyPrint
    stops with a BaseException for that, which callers catching Exception
    would miss, so it is raised again as this."""


# --- Plain data for the template --------------------------------------------------------


@dataclass
class Cell:
    text: str
    illustrative: bool = False
    numeric: bool = False
    mark: Markup | None = None  # a drawn mark printed before the text, such as a Harvey ball (the deck's)
    alt: str = ""  # the mark in words, for a reader of the deck as text
    fill: float | None = None  # how full the mark is drawn, 0 to 1; None with a mark is "not yet known"


@dataclass
class Block:
    """One element of a section: a paragraph, a list, a table or a chart.

    Tables and charts are exhibits: numbered, titled above, sourced below."""

    kind: str  # "p" | "list" | "table" | "chart" | "subhead"
    text: str = ""
    items: list[str] = field(default_factory=list)
    ordered: bool = False
    number: int | None = None
    title: str = ""
    headers: list[str] = field(default_factory=list)
    rows: list[list[Cell]] = field(default_factory=list)
    numeric_columns: set[int] = field(default_factory=set)
    svg: Markup | None = None
    unit: str = ""  # what the exhibit measures: metric, unit, scope, period
    sticker: str = ""  # "Illustrative" or "Preliminary", printed at the exhibit's top right
    source: str = ""
    note: str = ""
    wide: bool = False
    lead_row: int | None = None  # the row to highlight, such as the leading option (the deck's)
    mark_columns: set[int] = field(default_factory=set)  # columns of marks, centred (the deck's)
    alt: str = ""  # a drawing in words, for a reader of the deck as text (the deck's)
    # A chart's numbers, for the editable PowerPoint copy: "line" (one series per
    # case over the categories) or "range" (each driver's value at -20% and +20%).
    chart: str = ""
    categories: list[str] = field(default_factory=list)
    series: list[tuple[str, list[float]]] = field(default_factory=list)
    placements: list[tuple[int, int]] = field(default_factory=list)  # a risk matrix's (likelihood, impact) per row


@dataclass
class Section:
    key: str
    label: str  # short name for the running header
    heading: str  # the message; the label when no storyline gives one
    standfirst: str = ""
    blocks: list[Block] = field(default_factory=list)
    number: str = ""


@dataclass
class Figure:
    label: str
    value: str
    illustrative: bool


@dataclass
class Point:
    """One line of the summary: a bold claim (a section's heading) and what follows from it."""

    claim: str
    text: str = ""


@dataclass
class ReportContext:
    title: str
    question: str
    date: str
    created: str  # ISO date for the PDF metadata
    lang: str
    status: str
    brief: list[tuple[str, str]]
    lead: str
    points: list[Point]
    figures: list[Figure]
    decisions: list[str]
    use_note: list[str]  # who may use the memo, how it was made, how to read its figures
    ai_statement: str  # also the PDF's description metadata
    sections: list[Section]
    appendices: list[Section]


def report_context(report: FinalConsultingReport, *, run_id: str | None = None,
                   prepared_on: date | None = None) -> ReportContext:
    """Everything the template prints, as plain data (no HTML).

    The body carries the argument: findings, economics, options, the
    recommendation, risks and next steps. The decision's context, the full
    action plan and the method go to the appendix, so the body stays short
    enough to read before a meeting."""
    if report.conversation_reply is not None:
        raise ValueError("A chat reply is not a report; there is nothing to export as a PDF.")

    exhibits = _Counter()
    framing = report.problem_framing
    question = _text(framing.decision_question if framing and framing.decision_question.strip()
                     else report.business_input.problem)
    storyline = {slide.slide_id: slide for slide in report.deck_outline.slides} if report.deck_outline else {}
    model = _scenario_set(report)
    illustrative = _assumption_led(model)

    sections = [
        section for section in (
            _answer_section(report),
            _evidence_section(report, storyline, exhibits),
            _economics_section(report, storyline, model, exhibits, illustrative),
            _options_section(report, storyline, exhibits),
            _recommendation_section(report, storyline),
            _risks_section(report, storyline, exhibits),
            _next_steps_section(report, storyline, exhibits),
        ) if section is not None
    ]
    for index, section in enumerate(sections, start=1):
        section.number = str(index)
    appendices = [
        section for section in (
            _context_appendix(report),
            _assumptions_appendix(report, model, exhibits, illustrative),
            _action_plan_appendix(report, exhibits),
            _hypotheses_appendix(report, exhibits),
            _structure_appendix(report),
            _data_appendix(report, exhibits),
            _sources_appendix(report),
        ) if section is not None
    ]
    for index, section in enumerate(appendices):
        section.number = chr(ord("A") + index)
    for section in sections + appendices:
        for block in section.blocks:
            _drop_empty_columns(block)

    lead, points = _summary(report, sections)
    prepared_on = prepared_on or date.today()
    assumptions = next((s.number for s in appendices if s.key == "assumptions"), "")
    ai_statement = _ai_statement(report, model, prepared_on)
    texts = [question, lead, *(p.claim for p in points)]
    cover = storyline.get("cover")
    title = _text(cover.action_title).rstrip(".") if cover is not None and cover.action_title.strip() else ""
    return ReportContext(
        title=title or _short_title(" ".join(question.split())),
        question=question,
        date=_long_date(prepared_on),
        created=prepared_on.isoformat(),
        lang="th" if any(THAI.search(t) for t in texts) else "en",
        status=STATUS,
        brief=_brief(report),
        lead=lead,
        points=points,
        figures=_key_figures(model),
        decisions=_texts(report.deck_outline.decisions_requested if report.deck_outline else []),
        use_note=_use_note(report, model, ai_statement, assumptions, run_id),
        ai_statement=ai_statement,
        sections=sections,
        appendices=appendices,
    )


class _Counter:
    def __init__(self) -> None:
        self.value = 0

    def next(self) -> int:
        self.value += 1
        return self.value


def _text(value: object) -> str:
    """One line of agent text, whitespace collapsed and false precision trimmed."""
    text = " ".join(str(value or "").split())
    return _TRAILING_ZERO_CENTS.sub(r"\1", text)


_PLACEHOLDER = re.compile(r"^[a-z0-9]+(?:_[a-z0-9]+)+$|^not provided\.?$", re.I)


def _texts(items: list[str] | None) -> list[str]:
    """Agent list items worth printing: no blanks, no "Not provided", no leaked
    identifiers such as "priority_actions_placeholder_removed"."""
    return [t for t in (_text(item) for item in items or []) if t and not _PLACEHOLDER.match(t)]


def _cell(value: object, *, numeric: bool = False) -> Cell:
    text = _text(value)
    illustrative = ILLUSTRATIVE in text
    if illustrative:
        text = text.replace(ILLUSTRATIVE, "").strip()
    if _PLACEHOLDER.match(text):
        text = ""
    return Cell(text or "-", illustrative=illustrative, numeric=numeric)


def _drop_empty_columns(block: Block) -> None:
    """A table column with nothing in any row says nothing: drop it (never the first)."""
    if block.kind != "table" or not block.rows:
        return
    keep = [i for i in range(len(block.headers))
            if i == 0 or any(i < len(row) and row[i].text != "-" for row in block.rows)]
    if len(keep) == len(block.headers):
        return
    block.headers = [block.headers[i] for i in keep]
    block.rows = [[row[i] for i in keep if i < len(row)] for row in block.rows]
    block.numeric_columns = {new for new, old in enumerate(keep) if old in block.numeric_columns}


def _heading(storyline: dict, slide_id: str, fallback: str) -> tuple[str, str]:
    """The section's message heading and standfirst, from the deck storyline when the run wrote one."""
    slide = storyline.get(slide_id)
    if slide is None or not slide.action_title.strip():
        return fallback, ""
    return _text(slide.action_title).rstrip("."), _text(slide.so_what)


def _scenario_set(report: FinalConsultingReport) -> ScenarioSet | None:
    if report.financial_model is not None:
        return report.financial_model
    if report.financial_assumptions is not None:
        return report.financial_assumptions.financial_model
    return None


# --- Executive summary ------------------------------------------------------------------


def _summary(report: FinalConsultingReport, sections: list[Section]) -> tuple[str, list[Point]]:
    """The answer in one or two sentences, then the claims it rests on.

    When the run wrote a storyline, the claims are the body's own section
    headings in order, each with its one-line consequence, so the summary page
    can be read alone and every claim points to the section that argues it."""
    memo, deck, answer = report.executive_memo, report.deck_outline, report.advisor_answer
    argued = [Point(s.heading, s.standfirst) for s in sections if s.standfirst]
    if deck is not None and deck.governing_thought.strip() and len(argued) >= 3:
        return _text(deck.governing_thought), argued
    if memo is not None and memo.recommendation.strip():
        points = _texts(deck.supporting_arguments) if deck and deck.supporting_arguments else _texts(memo.rationale)
        return _text(memo.recommendation), [Point(p) for p in points[:5]]
    if answer is not None:
        return _text(answer.answer), [Point(p) for p in _texts(answer.key_points)[:5]]
    if deck is not None and deck.governing_thought.strip():
        return _text(deck.governing_thought), [Point(p) for p in _texts(deck.supporting_arguments)[:5]]
    if report.data_insight is not None:
        return _text(report.data_insight.headline), [Point(p) for p in _texts(report.data_insight.findings)[:5]]
    if report.root_cause is not None:
        return _text(report.root_cause.symptom), [Point(p) for p in _texts(report.root_cause.most_likely_root_causes)[:5]]
    return "", []


def _assumption_led(model: ScenarioSet | None) -> bool:
    """The engines mark a figure "(illustrative)" when it rests on an assumption."""
    return model is not None and any(ILLUSTRATIVE in str(v) for v in model.base.display_figures.values())


def _key_figures(model: ScenarioSet | None) -> list[Figure]:
    """Three or four base-case figures for the summary's margin."""
    if model is None:
        return []
    base = model.base
    shown = base.display_figures
    figures: list[Figure] = []

    def add(label: str, key: str, unit: str = "") -> None:
        raw = shown.get(key)
        if not raw:
            return
        cell = _cell(raw)
        figures.append(Figure(label, _compact(cell.text) + unit, cell.illustrative))

    add("Customers needed to break even", "break_even_customers")
    if base.payback_month is not None:
        figures.append(Figure("Payback", f"Month {base.payback_month}", True))
    elif base.lines:
        figures.append(Figure("Payback", f"Not within {base.horizon_months} months", True))
    add("Peak funding need", "peak_funding_need", f" {base.currency}" if base.currency else "")
    add(f"Cash position at month {base.horizon_months}", "cumulative_cash_at_horizon",
        f" {base.currency}" if base.currency else "")
    return figures[:4]


def _compact(text: str) -> str:
    """'≈1,300,000' -> '≈1.3M', '≈570,000' -> '≈570K'; smaller numbers keep their digits."""
    match = re.fullmatch(r"([≈~]?)(-?)([\d,]+)(?:\.\d+)?", text.strip())
    if not match:
        return text
    value = int(match.group(3).replace(",", ""))
    if value >= 1_000_000:
        return f"{match.group(1)}{match.group(2)}{value / 1_000_000:.1f}M".replace(".0M", "M")
    if value >= 100_000:
        return f"{match.group(1)}{match.group(2)}{value / 1_000:.0f}K"
    return text


def _brief(report: FinalConsultingReport) -> list[tuple[str, str]]:
    brief = report.business_input
    rows = [("Geography", brief.geography), ("Customers", brief.target_customers), ("Budget", brief.budget)]
    return [(label, _text(value)) for label, value in rows if value and value.strip()]


def _long_date(day: date) -> str:
    return f"{day.day} {day:%B %Y}"


def _model_names(report: FinalConsultingReport) -> list[str]:
    """'claude-haiku-5-5' -> 'Claude Haiku 5.5', in the order the run first used each."""
    names: list[str] = []
    for step in report.usage.steps:
        match = re.fullmatch(r"claude-([a-z]+)-(\d+)(?:-(\d+))?", step.model or "")
        name = (f"Claude {match.group(1).capitalize()} {match.group(2)}" + (f".{match.group(3)}" if match.group(3) else "")
                if match else _text(step.model))
        if name and name not in names:
            names.append(name)
    return names


def _ai_statement(report: FinalConsultingReport, model: ScenarioSet | None, prepared_on: date) -> str:
    """What the AI did and what code did, in one paragraph: the part a partner
    would otherwise say in the room."""
    names = _model_names(report)
    computed = []
    if model is not None:
        computed.append("every financial figure")
    if report.options_evaluation is not None and report.options_evaluation.options:
        computed.append("the weighted option scores")
    if report.capacity_model is not None:
        computed.append("the capacity figures")
    statement = (f"Written by {PRODUCT}, an AI analysis system, with {' and '.join(names) or 'a language model'} "
                 f"on {_long_date(prepared_on)}. The model framed the question, proposed the assumptions and scores, "
                 "and wrote the text")
    if computed:
        statement += f"; code computed {', '.join(computed[:-1]) + ' and ' + computed[-1] if len(computed) > 1 else computed[0]} from them"
    return statement + ". No consultant has reviewed this document."


def _use_note(report: FinalConsultingReport, model: ScenarioSet | None, ai_statement: str,
              assumptions: str, run_id: str | None) -> list[str]:
    """Who may use the memo and how to read its figures, in the product's own words."""
    data = report.data_profile is not None or bool(report.data_analysis_results)
    where = f" in Appendix {assumptions}" if assumptions else ""
    lines = [
        "For the internal decision-making of the organisation that commissioned it; others should not rely on it. "
        "It is not legal, tax or accounting advice.",
        ai_statement,
        "Figures come from the brief" + (", the uploaded data" if data else "")
        + f" and the stated assumptions{where}; none has been audited."
        + (" Figures marked Illustrative, or underlined with a dashed line, rest on assumptions "
           "not yet validated: they are estimates, not forecasts." if model is not None else ""),
    ]
    if report.web_research is not None and report.web_research.sources:
        lines.append("Facts from public web sources are cited by number and listed in the appendix; "
                     "nobody has verified them.")
    if run_id:
        lines.append(f"Run reference: {_text(run_id)}")
    return lines


# --- Body sections ----------------------------------------------------------------------


def _answer_section(report: FinalConsultingReport) -> Section | None:
    """A direct answer's assumptions, caveats and next step (quick mode)."""
    answer = report.advisor_answer
    if answer is None:
        return None
    blocks: list[Block] = []
    if _texts(answer.assumptions):
        blocks += [Block("subhead", text="Assumptions"), Block("list", items=_texts(answer.assumptions))]
    if _texts(answer.caveats):
        blocks += [Block("subhead", text="Caveats"), Block("list", items=_texts(answer.caveats))]
    if answer.recommended_next_step.strip():
        blocks += [Block("subhead", text="Next step"), Block("p", text=_text(answer.recommended_next_step))]
    if answer.deeper_analysis_recommended and answer.deeper_analysis_reason.strip():
        blocks.append(Block("p", text=_text(answer.deeper_analysis_reason)))
    if not blocks:
        return None
    return Section("answer", "What the answer rests on", "What the answer rests on", blocks=blocks)




def _evidence_section(report: FinalConsultingReport, storyline: dict, exhibits: _Counter) -> Section | None:
    blocks: list[Block] = []
    insight = report.data_insight
    if insight is not None:
        blocks.append(Block("p", text=_text(insight.headline)))
        blocks.append(Block("list", items=_texts(insight.findings)))
        if _texts(insight.data_limitations):
            blocks += [Block("subhead", text="Limits of the data"), Block("list", items=_texts(insight.data_limitations))]
    for result in report.data_analysis_results:
        table = _analysis_table(result, exhibits)
        if table is not None:
            blocks.append(table)
    cause = report.root_cause
    if cause is not None:
        if not insight:
            blocks.append(Block("p", text=_text(cause.symptom)))
        blocks += [Block("subhead", text="Most likely causes"), Block("list", items=_texts(cause.most_likely_root_causes))]
        if _texts(cause.validation_plan):
            blocks += [Block("subhead", text="How each will be confirmed"), Block("list", items=_texts(cause.validation_plan))]
    synthesis = report.insight_synthesis
    if synthesis is not None:
        if _texts(synthesis.key_insights):
            blocks.append(Block("list", items=_texts(synthesis.key_insights)[:3]))
        statuses = synthesis.hypothesis_support_status
        if statuses:
            counts = {label: sum(1 for s in statuses if HYPOTHESIS_STATUS.get(s.status) == label)
                      for label in HYPOTHESIS_STATUS.values()}
            tally = ", ".join(f"{n} {label.lower()}" for label, n in counts.items() if n)
            blocks.append(Block("p", text=f"Of {len(statuses)} hypotheses tested against the evidence so far: {tally}. "
                                          "Each is listed with its evidence in the appendix."))
    if not blocks:
        return None
    heading, standfirst = _heading(storyline, "evidence_status", "What the evidence says")
    return Section("evidence", "The evidence", heading, standfirst, blocks)


def _column_label(key: object) -> str:
    """An analysis column key as a heading: "missing_percentage" becomes "Missing percentage"."""
    text = _text(key)
    if re.fullmatch(r"[a-z0-9]+(?:_[a-z0-9]+)+", text):
        text = text.replace("_", " ").capitalize()
    return text


def _analysis_table(result, exhibits: _Counter) -> Block | None:
    rows = result.result_table[:12]
    if not rows:
        return None
    headers = list(rows[0].keys())[:6]
    numeric = {i for i, h in enumerate(headers) if all(isinstance(r.get(h), (int, float)) for r in rows)}
    body = [[_cell(_number(r.get(h)) if i in numeric else r.get(h), numeric=i in numeric) for i, h in enumerate(headers)]
            for r in rows]
    return Block("table", number=exhibits.next(), title=_text(result.title), headers=[_column_label(h) for h in headers],
                 rows=body, numeric_columns=numeric, source="Uploaded data, computed in Python.",
                 note=_text(result.summary))


def _economics_section(report: FinalConsultingReport, storyline: dict, model: ScenarioSet | None,
                       exhibits: _Counter, illustrative: bool) -> Section | None:
    if model is None:
        return None
    heading, standfirst = _heading(storyline, "financials", "The economics")
    if not model.base.lines:
        # No price, so the engine computed no revenue and no cash: no table or
        # curve of its zeros. The memo's own account of the money stands alone.
        memo = report.executive_memo
        if memo is None or not memo.financial_implications.strip():
            return None
        return Section("economics", "The economics", heading, standfirst,
                       [Block("p", text=_text(memo.financial_implications))])
    blocks: list[Block] = []
    logic = report.financial_assumptions.break_even_logic if report.financial_assumptions else None
    if logic is not None and logic.interpretation.strip():
        blocks.append(Block("p", text=_text(logic.interpretation)))
        if logic.key_constraint.strip():
            blocks.append(Block("p", text=_text(logic.key_constraint)))
    elif report.executive_memo is not None and report.executive_memo.financial_implications.strip():
        blocks.append(Block("p", text=_text(report.executive_memo.financial_implications)))

    base = model.base
    money = f"{base.currency}, " if base.currency else ""
    sticker = "Illustrative" if illustrative else ""
    scenarios = [("Low", model.low), ("Base", model.base), ("High", model.high)]
    blocks.append(Block(
        "table", number=exhibits.next(), title="Scenario economics", sticker=sticker,
        unit=f"{money}{base.horizon_months}-month horizon, low, base and high cases",
        headers=["", *(name for name, _ in scenarios)],
        rows=_scenario_rows(scenarios), numeric_columns={1, 2, 3},
        source="Computed by the financial engine from the driver assumptions in the appendix.",
        note="Underlined figures rest on assumptions not yet validated." if illustrative else "",
    ))
    chart = cash_curve_svg(scenarios, base.currency)
    if chart is not None:
        months = max(len(model.lines) for _, model in scenarios)
        blocks.append(Block("chart", number=exhibits.next(), svg=chart, wide=True, sticker=sticker,
                            chart="line", categories=[str(m) for m in range(1, months + 1)],
                            series=[(name, [line.cumulative_cash for line in model.lines])
                                    for name, model in scenarios if model.lines],
                            title="Cumulative cash by month",
                            unit=f"{money}months 1-{base.horizon_months}, one line per case",
                            source="Computed by the financial engine.",
                            note="The curves move with the price, conversion and cost assumptions."))
    return Section("economics", "The economics", heading, standfirst, blocks)


def _scenario_rows(scenarios: list[tuple[str, FinancialModel]]) -> list[list[Cell]]:
    def figure(m: FinancialModel, key: str, raw: float | None) -> Cell:
        shown = m.display_figures.get(key)
        return _cell(shown if shown else _number(raw), numeric=True)

    def payback(m: FinancialModel) -> Cell:
        if m.payback_month is not None:
            return Cell(f"Month {m.payback_month}", illustrative=True, numeric=True)
        if not m.lines:  # no price, so no cash line to pay back
            return Cell("-", numeric=True)
        return Cell(f"After month {m.horizon_months}", illustrative=True, numeric=True)

    def budget(m: FinancialModel) -> Cell:
        return Cell({True: "Yes", False: "No"}.get(m.within_budget, "-"), numeric=True)

    rows = [
        ["Price per customer per month", *[figure(m, "price_used_per_month", m.price_used_per_month) for _, m in scenarios]],
        ["Customers needed to break even", *[figure(m, "break_even_customers", m.break_even_customers) for _, m in scenarios]],
        ["Payback", *[payback(m) for _, m in scenarios]],
        ["Peak funding need", *[figure(m, "peak_funding_need", m.peak_funding_need) for _, m in scenarios]],
        [f"Cash position at month {scenarios[1][1].horizon_months}",
         *[figure(m, "cumulative_cash_at_horizon", m.cumulative_cash_at_horizon) for _, m in scenarios]],
        ["Within the budget", *[budget(m) for _, m in scenarios]],
    ]
    kept = [row for row in rows if any(cell.text != "-" for cell in row[1:])]
    return [[Cell(row[0]), *row[1:]] for row in kept]


def _options_section(report: FinalConsultingReport, storyline: dict, exhibits: _Counter) -> Section | None:
    evaluation = report.options_evaluation
    if evaluation is None or not evaluation.options:
        return None
    heading, standfirst = _heading(storyline, "options", "The options")
    criteria = [c.name for c in evaluation.criteria]
    headers = ["Option", *[f"{_text(c.name)} ({c.weight_pct:g}%)" for c in evaluation.criteria], "Weighted score"]
    rows = []
    for option in sorted(evaluation.options, key=lambda o: o.rank):
        scores = {s.criterion: s.score for s in option.scores}
        name = _text(option.option) + (" (do nothing)" if option.is_do_nothing else "")
        rows.append([Cell(name), *[Cell(str(scores.get(c, "-")), numeric=True) for c in criteria],
                     Cell(f"{option.weighted_score:.2f}", numeric=True)])
    blocks = [
        Block("p", text=f"{_text(evaluation.leading_option)} leads, {evaluation.margin_over_next:.2f} points ahead "
                        f"of the next option. {_text(evaluation.decisive_tradeoff)}"),
        Block("table", number=exhibits.next(), title="Options scored against the decision criteria",
              unit="Score from 1 to 5 per criterion, criterion weight in brackets",
              headers=headers, rows=rows, numeric_columns=set(range(1, len(headers))), wide=len(criteria) > 3,
              source="Criterion scores are judgements from the analysis; weighted scores are computed from them.",
              note="Each option's key risk is in the risks section."),
    ]
    if _texts(evaluation.warnings):
        blocks.append(Block("list", items=_texts(evaluation.warnings)))
    return Section("options", "The options", heading, standfirst, blocks)


def _recommendation_section(report: FinalConsultingReport, storyline: dict) -> Section | None:
    memo = report.executive_memo
    if memo is None or not memo.recommendation.strip():
        return None
    heading, standfirst = _heading(storyline, "recommendation", "Recommendation")
    blocks = [Block("p", text=_text(memo.recommendation))]
    if _texts(memo.rationale):
        blocks += [Block("subhead", text="Why"), Block("list", items=_texts(memo.rationale)[:3])]
    if _texts(memo.expected_impact):
        blocks += [Block("subhead", text="What it should achieve"), Block("list", items=_texts(memo.expected_impact)[:3])]
    return Section("recommendation", "Recommendation", heading, standfirst, blocks)


def _priority_actions(report: FinalConsultingReport) -> list:
    actions = report.executive_memo.priority_actions if report.executive_memo else []
    return sorted(actions or report.action_plan.priority_actions, key=lambda a: a.priority)


def _actions_table(actions: list, exhibits: _Counter, title: str) -> Block:
    rows = [[_cell(a.priority), _cell(a.action), _cell(a.owner), _cell(a.timing), _cell(a.success_metric)]
            for a in actions]
    return Block("table", number=exhibits.next(), title=title, wide=True,
                 headers=["", "Action", "Owner", "When", "Done when"], rows=rows,
                 source="Recommendation and execution plan.")


def _next_steps_section(report: FinalConsultingReport, storyline: dict, exhibits: _Counter) -> Section | None:
    """The first actions and the gates the decision passes through; the full plan is in the appendix."""
    actions = _priority_actions(report)
    first = [a for a in actions if a.priority == actions[0].priority][:3] if actions else []
    gates = _texts(report.decision_roadmap)
    if not first and not gates:
        return None
    heading, standfirst = _heading(storyline, "roadmap", "Next steps")
    blocks: list[Block] = []
    if first:
        more = len(actions) - len(first)
        table = _actions_table(first, exhibits, "First actions")
        if more:
            table.note = f"{more} further action{'s are' if more > 1 else ' is'} listed in the action plan in the appendix."
        blocks.append(table)
    if gates:
        blocks += [Block("subhead", text="Decision gates"), Block("list", items=gates, ordered=True)]
    return Section("next_steps", "Next steps", heading, standfirst, blocks)


def _risks_section(report: FinalConsultingReport, storyline: dict, exhibits: _Counter) -> Section | None:
    risks = report.executive_memo.risks_and_mitigations if report.executive_memo else []
    if not risks:
        return None
    heading, standfirst = _heading(storyline, "risks", "Risks and how to control them")
    blocks = [Block("table", number=exhibits.next(), title="Risks to the recommendation and their controls",
                    wide=True, headers=["Risk", "Why it matters", "Control"],
                    rows=[[_cell(r.risk), _cell(r.why_it_matters), _cell(r.mitigation)] for r in risks],
                    source="Risk review of the recommendation; likelihoods are judgements, not measured.")]
    return Section("risks", "Risks", heading, standfirst, blocks)


# --- Appendices -------------------------------------------------------------------------


def _context_appendix(report: FinalConsultingReport) -> Section | None:
    """The situation, the question, what success means and what could change the answer."""
    framing = report.problem_framing
    if framing is None:
        return None
    blocks: list[Block] = []
    for text in (framing.scq.situation, framing.scq.complication):
        if text.strip():
            blocks.append(Block("p", text=_text(text)))
    if framing.decision_question.strip():
        blocks.append(Block("p", text=f"The question this memo answers: {_text(framing.decision_question)}"))
    if framing.scope.decision_owner.strip():
        blocks.append(Block("p", text=f"Decision owner: {_text(framing.scope.decision_owner).rstrip('.')}."))
    if _texts(framing.success_criteria):
        blocks += [Block("subhead", text="What a good decision achieves"),
                   Block("list", items=_texts(framing.success_criteria))]
    if _texts(framing.key_unknowns):
        blocks += [Block("subhead", text="What could change the answer"),
                   Block("list", items=_texts(framing.key_unknowns))]
    if not blocks:
        return None
    return Section("context", "Decision context", "The decision and what could change it", blocks=blocks)


def _assumptions_appendix(report: FinalConsultingReport, model: ScenarioSet | None, exhibits: _Counter,
                          illustrative: bool) -> Section | None:
    drivers = report.financial_assumptions.driver_assumptions if report.financial_assumptions else []
    blocks: list[Block] = []
    if drivers:
        rows = [[_cell(d.driver), _cell(d.worst_case_value, numeric=True), _cell(d.base_case_value, numeric=True),
                 _cell(d.best_case_value, numeric=True), _cell(d.validation_source)] for d in drivers]
        blocks.append(Block(
            "table", number=exhibits.next(), title="Driver assumptions by case", wide=True,
            headers=["Driver", "Low", "Base", "High", "How to validate"], rows=rows, numeric_columns={1, 2, 3},
            source="Brief and stated assumptions; management-provided figures are used where the brief gives them."))
    bars = [bar for bar in model.tornado if bar.low_value is not None and bar.high_value is not None][:5] if model else []
    chart = tornado_svg(bars, model.base.break_even_customers) if model else None
    if chart is not None:
        blocks.append(Block("chart", number=exhibits.next(), svg=chart, wide=True,
                            sticker="Illustrative" if illustrative else "",
                            chart="range", categories=[driver_label(bar.driver) for bar in bars],
                            series=[("Driver 20% down", [bar.low_value for bar in bars]),
                                    ("Driver 20% up", [bar.high_value for bar in bars])],
                            title="Which assumptions move break-even most",
                            unit="Customers needed to break even when one driver moves 20% down or up",
                            source="Computed by the financial engine; drivers sorted by their effect.",
                            note="Each bar varies one driver and holds the others at the base case."))
    if not blocks:
        return None
    return Section("assumptions", "Assumptions", "Assumptions behind the figures", blocks=blocks)


def _action_plan_appendix(report: FinalConsultingReport, exhibits: _Counter) -> Section | None:
    actions = _priority_actions(report)
    plan = report.action_plan
    phases = [("First 30 days", _texts(plan.next_30_days)), ("Days 31-60", _texts(plan.next_60_days)),
              ("Days 61-90", _texts(plan.next_90_days))]
    blocks: list[Block] = []
    if actions:
        blocks.append(_actions_table(actions, exhibits, "All priority actions"))
    else:  # the action table already carries what happens when
        for name, items in phases:
            if items:
                blocks += [Block("subhead", text=name), Block("list", items=items)]
    if not blocks:
        return None
    return Section("action_plan", "Action plan", "The full action plan", blocks=blocks)


def _hypotheses_appendix(report: FinalConsultingReport, exhibits: _Counter) -> Section | None:
    synthesis = report.insight_synthesis
    if synthesis is None or not synthesis.hypothesis_support_status:
        return None
    rows = [[_cell(s.hypothesis), _cell(HYPOTHESIS_STATUS.get(s.status, s.status)), _cell(s.rationale)]
            for s in synthesis.hypothesis_support_status]
    untested = any(s.status == "inconclusive" for s in synthesis.hypothesis_support_status)
    return Section("hypotheses", "Hypotheses", "What the evidence says on each hypothesis", blocks=[
        Block("table", number=exhibits.next(), title="Hypotheses and the evidence so far", wide=True,
              sticker="Preliminary" if untested else "",
              headers=["Hypothesis", "Status", "Evidence"], rows=rows,
              source="Analysis of the brief" + (" and the uploaded data" if report.data_profile else "") + "."),
    ])


def _structure_appendix(report: FinalConsultingReport) -> Section | None:
    tree = report.issue_tree
    if tree is None or not tree.branches:
        return None
    blocks: list[Block] = []
    if tree.branch_logic.strip():
        blocks.append(Block("p", text=_text(tree.branch_logic)))
    for branch in tree.branches:
        blocks += [Block("subhead", text=_text(branch.name)), Block("list", items=_texts(branch.questions))]
    return Section("structure", "Problem structure", "How the question was broken down", blocks=blocks)


def _data_appendix(report: FinalConsultingReport, exhibits: _Counter) -> Section | None:
    profile = report.data_profile
    if profile is None:
        return None
    blocks = [Block("p", text=f"{_text(profile.file_name)}: {profile.row_count:,} rows and {profile.column_count} columns"
                              + (f", {profile.duplicate_row_count:,} duplicate rows." if profile.duplicate_row_count else "."))]
    if _texts(profile.data_quality_notes):
        blocks += [Block("subhead", text="Data quality"), Block("list", items=_texts(profile.data_quality_notes))]
    return Section("data", "Data", "The uploaded data", blocks=blocks)


def _sources_appendix(report: FinalConsultingReport) -> Section | None:
    research = report.web_research
    if research is None or not research.sources:
        return None
    facts = [_text(f.claim) + (f" ({_text(f.as_of)})" if f.as_of.strip() else "") + " " + "".join(f"[{i}]" for i in f.source_ids)
             for f in research.facts]
    sources = [f"[{s.id}] {_text(s.title) or s.url} - {s.url}" + (f" ({_text(s.page_age)})" if s.page_age.strip() else "")
               for s in research.sources]
    blocks = []
    if facts:
        blocks += [Block("subhead", text="Facts found"), Block("list", items=facts)]
    blocks += [Block("subhead", text="Sources"), Block("list", items=sources)]
    return Section("sources", "Sources", "Public sources", blocks=blocks)


def _number(value: Any) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "-"
    if isinstance(value, (int, float)):
        if float(value).is_integer() or abs(value) >= 100:
            return f"{value:,.0f}"
        return f"{value:,.2f}"
    return _text(value)


# --- Charts (inline SVG, drawn here so their numbers are the engine's) -------------------

_CHART_FONT = "Plex, 'Plex Thai', sans-serif"
_INK, _MUTED, _RULE, _ACCENT, _ACCENT_SOFT = "#212427", "#6b7078", "#d9dbde", "#0f5f5c", "#93bdb8"


def _axis_label(value: float) -> str:
    size = abs(value)
    if size >= 1_000_000:
        text = f"{value / 1_000_000:.1f}M"
    elif size >= 1_000:
        text = f"{value / 1_000:.0f}K"
    else:
        text = f"{value:,.0f}"
    return text.replace(".0M", "M")


def _ticks(low: float, high: float, count: int = 5) -> list[float]:
    span = high - low or abs(high) or 1.0
    raw = span / count
    magnitude = 10 ** math.floor(math.log10(raw))
    step = next(m * magnitude for m in (1, 2, 2.5, 5, 10) if m * magnitude >= raw)
    start = math.floor(low / step) * step
    ticks = [round(start, 10)]
    while ticks[-1] < high - step * 0.001:  # the top tick reaches the highest value, so no line leaves the plot
        ticks.append(round(ticks[-1] + step, 10))
    return ticks


def cash_curve_svg(scenarios: list[tuple[str, FinancialModel]], currency: str = "",
                   height: int = 250) -> Markup | None:
    """Cumulative cash by month, one line per scenario, labelled at the line ends
    (no legend). `height` is in the drawing's units, 640 wide: the deck draws it
    taller, to fill its page."""
    series = [(name, [line.cumulative_cash for line in model.lines]) for name, model in scenarios if model.lines]
    if not series or all(all(v == 0 for v in values) for _, values in series):
        return None
    months = max(len(values) for _, values in series)
    every = [v for _, values in series for v in values]
    ticks = _ticks(min(min(every), 0), max(max(every), 0))
    low, high = ticks[0], ticks[-1]
    width, left, right, top, bottom = 640, 56, 70, 12, 28
    plot_w, plot_h = width - left - right, height - top - bottom

    def x(month: int) -> float:
        return left + plot_w * (month - 1) / max(months - 1, 1)

    def y(value: float) -> float:
        return top + plot_h * (high - value) / ((high - low) or 1)

    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" class="chart" role="img" '
             f'font-family="{_CHART_FONT}" font-size="11">']
    for tick in ticks:
        color = _INK if tick == 0 else _RULE
        parts.append(f'<line x1="{left}" x2="{left + plot_w}" y1="{y(tick):.1f}" y2="{y(tick):.1f}" stroke="{color}" stroke-width="{1 if tick == 0 else 0.6}"/>')
        parts.append(f'<text x="{left - 8}" y="{y(tick) + 4:.1f}" text-anchor="end" fill="{_MUTED}">{escape(_axis_label(tick))}</text>')
    step = 3 if months <= 24 else 6
    for month in range(1, months + 1):
        if month == 1 or month % step == 0:
            parts.append(f'<text x="{x(month):.1f}" y="{height - 8}" text-anchor="middle" fill="{_MUTED}">{month}</text>')
    styles = {"Base": (_ACCENT, 2.4, ""), "Low": (_MUTED, 1.4, ' stroke-dasharray="5 4"'), "High": (_ACCENT_SOFT, 1.6, "")}
    labels = []
    for name, values in series:
        color, stroke, dash = styles.get(name, (_MUTED, 1.4, ""))
        points = " ".join(f"{x(i + 1):.1f},{y(v):.1f}" for i, v in enumerate(values))
        parts.append(f'<polyline points="{points}" fill="none" stroke="{color}" stroke-width="{stroke}"{dash} stroke-linejoin="round"/>')
        labels.append([y(values[-1]), name, values[-1], color])
    labels.sort()
    for i in range(1, len(labels)):  # keep end labels from overlapping
        labels[i][0] = max(labels[i][0], labels[i - 1][0] + 13)
    for label_y, name, value, color in labels:
        parts.append(f'<text x="{left + plot_w + 6}" y="{label_y + 4:.1f}" fill="{color}" font-weight="600">'
                     f'{escape(name)} {escape(_axis_label(value))}</text>')
    parts.append("</svg>")
    return Markup("".join(parts))


def driver_label(driver: str) -> str:
    return DRIVER_LABELS.get(driver) or driver.rsplit(".", 1)[-1].replace("_pct", "").replace("_", " ").capitalize()


def tornado_svg(bars: list, base_value: float | None) -> Markup | None:
    """Break-even customers when each driver moves 20% down and up, widest effect first."""
    if not bars or base_value is None:
        return None
    values = [v for bar in bars for v in (bar.low_value, bar.high_value)] + [base_value]
    low, high = min(values), max(values)
    pad = (high - low) * 0.08 or 1
    low, high = low - pad, high + pad
    row_h, label_w, width, top = 30, 230, 640, 8
    plot_w = width - label_w - 20
    height = top + row_h * len(bars) + 26

    def x(value: float) -> float:
        return label_w + plot_w * (value - low) / ((high - low) or 1)

    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" class="chart" role="img" '
             f'font-family="{_CHART_FONT}" font-size="11">']
    for i, bar in enumerate(bars):
        y = top + i * row_h
        name = driver_label(bar.driver)
        a, b = sorted((bar.low_value, bar.high_value))
        parts.append(f'<text x="{label_w - 10}" y="{y + 15}" text-anchor="end" fill="{_INK}">{escape(name)}</text>')
        parts.append(f'<rect x="{x(a):.1f}" y="{y + 5}" width="{max(x(b) - x(a), 1.5):.1f}" height="{row_h - 12}" '
                     f'fill="{_ACCENT if i == 0 else _ACCENT_SOFT}"/>')
        parts.append(f'<text x="{x(a) - 4:.1f}" y="{y + 15}" text-anchor="end" fill="{_MUTED}">{escape(_number(a))}</text>')
        parts.append(f'<text x="{x(b) + 4:.1f}" y="{y + 15}" fill="{_MUTED}">{escape(_number(b))}</text>')
    base_x = x(base_value)
    parts.append(f'<line x1="{base_x:.1f}" x2="{base_x:.1f}" y1="{top}" y2="{height - 20}" stroke="{_INK}" stroke-width="1"/>')
    parts.append(f'<text x="{base_x:.1f}" y="{height - 6}" text-anchor="middle" fill="{_INK}">'
                 f'Base case {escape(_number(base_value))}</text>')
    parts.append("</svg>")
    return Markup("".join(parts))


# --- HTML and PDF -----------------------------------------------------------------------


def _environment() -> Environment:
    env = Environment(loader=FileSystemLoader(ASSETS_DIR), autoescape=select_autoescape(["html", "j2"]),
                      trim_blocks=True, lstrip_blocks=True)
    return env


def build_report_html(report: FinalConsultingReport, *, run_id: str | None = None,
                      prepared_on: date | None = None) -> str:
    """The memo as one self-contained HTML document (fonts referenced relative to assets/report)."""
    context = report_context(report, run_id=run_id, prepared_on=prepared_on)
    css = Markup((ASSETS_DIR / "report.css").read_text(encoding="utf-8"))
    return _environment().get_template("report.html.j2").render(doc=context, css=css)


_MSYS2_UCRT = Path("C:/msys64/ucrt64/bin")  # where `pacman -S mingw-w64-ucrt-x86_64-pango` installs Pango


def _prepare_native_libraries() -> None:
    """On Windows, cffi loads Pango with LoadLibrary, which resolves Pango's own
    dependencies through PATH, not through WEASYPRINT_DLL_DIRECTORIES. A different
    GLib earlier on PATH (Tesseract ships one) then crashes the process, so the
    configured directories go first. Fontconfig also needs to find its config."""
    if sys.platform != "win32":
        return
    if not os.environ.get("WEASYPRINT_DLL_DIRECTORIES") and _MSYS2_UCRT.joinpath("libpango-1.0-0.dll").is_file():
        os.environ["WEASYPRINT_DLL_DIRECTORIES"] = str(_MSYS2_UCRT)
    directories = [d for d in os.environ.get("WEASYPRINT_DLL_DIRECTORIES", "").split(";") if d.strip()]
    if not directories:
        return
    path = os.environ.get("PATH", "")
    missing = [d for d in directories if d not in path.split(os.pathsep)[: len(directories)]]
    if missing:
        os.environ["PATH"] = os.pathsep.join([*directories, path])
    fonts = Path(directories[0]).parent / "etc" / "fonts"
    if "FONTCONFIG_PATH" not in os.environ and fonts.is_dir():
        os.environ["FONTCONFIG_PATH"] = str(fonts)


def _weasyprint():
    _prepare_native_libraries()
    try:
        import weasyprint
    except (ImportError, OSError) as exc:  # missing package or missing Pango
        raise PdfUnavailableError(
            "PDF export needs WeasyPrint and the Pango text libraries; see docs/deployment.md."
        ) from exc
    return weasyprint


def pdf_available() -> bool:
    try:
        _weasyprint()
    except PdfUnavailableError:
        return False
    return True


def _assets_only_fetcher(weasyprint):
    from weasyprint.urls import FatalURLFetchingError, URLFetcher, URLFetcherResponse

    root = ASSETS_DIR.resolve()

    class AssetsOnlyFetcher(URLFetcher):
        """Serves data: URIs and files under assets/report; anything else stops the render."""

        def __init__(self) -> None:
            super().__init__(allowed_protocols=("data", "file"), fail_on_errors=True)

        def fetch(self, url, headers=None):
            if url.startswith("data:"):
                return super().fetch(url, headers)
            if url.startswith("file:"):
                path = Path(url2pathname(urlsplit(url).path)).resolve()
                if path.is_file() and path.is_relative_to(root):
                    kind = mimetypes.guess_type(path.name)[0] or ("font/ttf" if path.suffix == ".ttf" else "application/octet-stream")
                    return URLFetcherResponse(url, path.read_bytes(), {"Content-Type": kind})
            raise FatalURLFetchingError(f"Refused to load a resource outside the report assets: {url[:120]}")

    return AssetsOnlyFetcher()


def render_document(html: str):
    """The laid-out pages, for code that measures a layout before printing it."""
    weasyprint = _weasyprint()
    from weasyprint.urls import FatalURLFetchingError

    try:
        return weasyprint.HTML(string=html, base_url=ASSETS_DIR.as_uri() + "/",
                               url_fetcher=_assets_only_fetcher(weasyprint)).render()
    except FatalURLFetchingError as exc:
        raise PdfResourceError(str(exc)) from exc


def render_pdf(html: str) -> bytes:
    return render_document(html).write_pdf()


def build_pdf_report(report: FinalConsultingReport, *, run_id: str | None = None,
                     prepared_on: date | None = None) -> bytes:
    return render_pdf(build_report_html(report, run_id=run_id, prepared_on=prepared_on))
