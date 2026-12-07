"""The editable PowerPoint deck: page for page the PDF deck, nothing cut, every number from the engines.

Layout is checked by eye (`scripts/preview_deck.py`, then PowerPoint). What can
be asserted is that the file says what the PDF deck says, in the same order,
that it never shortens text, that its drawings come from structured fields and
engine numbers, and that PowerPoint will open it.
"""

from __future__ import annotations

import re
import zipfile
from dataclasses import replace
from io import BytesIO
from pathlib import Path

import pytest
from pptx import Presentation
from pptx.enum.chart import XL_CHART_TYPE
from pptx.enum.shapes import MSO_AUTO_SHAPE_TYPE, MSO_SHAPE_TYPE
from pptx.util import Emu

from core.demo_runs import load_demo_runs
from core.schemas import BusinessProblemInput, DeckExhibits, FinalConsultingReport, RiskRating
from utils.deck_pdf_exporter import FITS, deck_context
from utils.pdf_exporter import _scenario_set
from utils.pptx_exporter import (ACCENT, BALLS, FONT, LEAD_FILL, MARK_FONT, SLIDE_H, SLIDE_W, _e,
                                 build_pptx_report, plan_pages)

ROOT = Path(__file__).resolve().parent.parent
RUN_DIRS = [ROOT / "examples" / "runs", ROOT / "examples" / "eval_baselines" / "v2-routed-haiku-5-5" / "runs"]
DECKS = {f"{d.parent.name}/{run.name}": run.report for d in RUN_DIRS for run in load_demo_runs(d)
         if run.report.conversation_reply is None and run.report.deck_outline is not None and run.report.deck_outline.slides}
V2_RUNS = {run.name: run.report for run in load_demo_runs(RUN_DIRS[1])}
TELESALES = "AI Quality Control for Telesales Calls"


def _labelled(report: FinalConsultingReport) -> FinalConsultingReport:
    """A recorded run with risk ratings matching the memo's risks one for one, so the deck draws a matrix."""
    levels = ["high", "medium", "low"]
    risks = [RiskRating(risk=" ".join(r.risk.split()[:6]), likelihood=levels[i % 3], impact=levels[(i + i // 3) % 3],
                        control=" ".join(r.mitigation.split()[:12]))
             for i, r in enumerate(report.executive_memo.risks_and_mitigations)]
    deck = report.deck_outline
    return report.model_copy(update={"deck_outline": deck.model_copy(update={"exhibits": DeckExhibits(risks=risks)})})


def _open(report: FinalConsultingReport):
    return Presentation(BytesIO(build_pptx_report(report)))


def _shapes(container):
    for shape in container.shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from _shapes(shape)
        else:
            yield shape


def _paragraphs(slide) -> list[str]:
    """The text a reader sees on a slide, one entry per paragraph, table cells included."""
    found = []
    for shape in _shapes(slide):
        frames = []
        if shape.has_text_frame:
            frames.append(shape.text_frame)
        if shape.has_table:
            frames += [cell.text_frame for row in shape.table.rows for cell in row.cells]
        for frame in frames:
            found += [p.text for p in frame.paragraphs if p.text.strip()]
    return found


def _runs(presentation):
    for slide in presentation.slides:
        for shape in _shapes(slide):
            frames = [shape.text_frame] if shape.has_text_frame else []
            if shape.has_table:
                frames += [cell.text_frame for row in shape.table.rows for cell in row.cells]
            for frame in frames:
                for paragraph in frame.paragraphs:
                    yield from paragraph.runs


# --- What the pages say ----------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(DECKS))
def test_the_pages_follow_the_pdf_deck_in_order(name):
    report = DECKS[name]
    deck = deck_context(report)
    pages = plan_pages(deck)
    assert [p.kind for p in pages[:2]] == ["cover", "summary"]
    first = [p.slide.title for p in pages if p.kind == "body" and not p.cont]
    assert first == [s.title for s in deck.slides] + [s.title for s in deck.appendix]
    assert all(p.title == p.slide.title + ", cont." for p in pages if p.cont)
    presentation = _open(report)
    assert len(presentation.slides) == len(pages)
    for slide, page in zip(presentation.slides, pages):
        if page.kind == "body":
            assert page.title in _paragraphs(slide)


@pytest.mark.parametrize("name", sorted(DECKS))
def test_nothing_is_shortened_and_every_exhibit_is_printed_whole(name):
    report = DECKS[name]
    deck = deck_context(report)
    presentation = _open(report)
    text = "\n".join(t for slide in presentation.slides for t in _paragraphs(slide))
    for item in deck.slides + deck.appendix:
        blocks = [*item.main, *([item.exhibit] if item.exhibit else []), *item.below]
        for block in blocks:
            for row in block.rows:
                for cell in row:
                    assert cell.text in text, (item.key, cell.text)
            for entry in block.items:
                assert entry in text, (item.key, entry)
            if block.text:  # a subhead is set in capitals
                assert (block.text.upper() if block.kind == "subhead" else block.text) in text, (item.key, block.text)
    for point in deck.points:
        assert point.claim in text


def _source_has(deck, mark: str) -> bool:
    texts = [deck.title, *(p.claim for p in deck.points)]
    for item in deck.slides + deck.appendix:
        for block in [*item.main, *([item.exhibit] if item.exhibit else []), *item.below]:
            texts += [block.text, *block.items, *(c.text for row in block.rows for c in row)]
    return any(mark in t for t in texts)


@pytest.mark.parametrize("name", sorted(DECKS))
def test_no_text_ends_in_an_ellipsis_the_report_did_not_write(name):
    report = DECKS[name]
    deck = deck_context(report)
    presentation = _open(report)
    for slide in presentation.slides:
        for paragraph in _paragraphs(slide):
            if paragraph.rstrip().endswith(("...", "…")):
                assert _source_has(deck, paragraph.rstrip()), paragraph


@pytest.mark.parametrize("name", sorted(V2_RUNS))
def test_every_body_page_names_its_source(name):
    deck = deck_context(V2_RUNS[name])
    pages = plan_pages(deck)
    presentation = _open(V2_RUNS[name])
    for slide, page in zip(presentation.slides, pages):
        if page.kind == "body" and page.slide.source:
            assert f"Source: {page.slide.source}" in _paragraphs(slide)


# --- What the pages draw -----------------------------------------------------------------------


def test_option_scores_are_harvey_balls_and_the_leading_option_stands_out():
    report = V2_RUNS[TELESALES]
    options = next(s for s in deck_context(report).slides if s.key == "options").exhibit
    tables = [shape.table for slide in _open(report).slides for shape in _shapes(slide) if shape.has_table
              and [cell.text for cell in shape.table.rows[0].cells] == options.headers]
    assert len(tables) == 1
    table = tables[0]
    lead = options.lead_row + 1  # under the header row
    for cell in table.rows[lead].cells:
        assert cell.fill.fore_color.rgb == LEAD_FILL
        assert all(run.font.bold for run in cell.text_frame.paragraphs[0].runs if run.text.strip()
                   and not run.text.startswith(BALLS))
    marks = [cell.text_frame.paragraphs[0].runs[0] for row in list(table.rows)[1:] for cell in row.cells
             if cell.text.startswith(BALLS)]
    assert marks and all(run.font.name == MARK_FONT and run.font.color.rgb == ACCENT for run in marks)


def test_the_cash_curve_is_a_native_chart_of_the_engine_s_numbers():
    report = V2_RUNS[TELESALES]
    model = _scenario_set(report)
    engine = {"Low": model.low, "Base": model.base, "High": model.high}
    charts = [shape.chart for slide in _open(report).slides for shape in _shapes(slide) if shape.has_chart]
    line = next(chart for chart in charts if chart.chart_type == XL_CHART_TYPE.LINE)
    assert [series.name for series in line.plots[0].series] == ["Low", "Base", "High"]
    for series in line.plots[0].series:
        expected = [round(month.cumulative_cash, 2) for month in engine[series.name].lines]
        assert list(series.values) == pytest.approx(expected)


def test_the_risk_matrix_places_one_numbered_dot_per_rated_risk():
    report = _labelled(V2_RUNS[TELESALES])
    risks = next(s for s in deck_context(report).slides if s.key == "risks").exhibit
    assert risks.kind == "matrix"
    slide = next(s for s in _open(report).slides if any(p == "Likelihood" for p in _paragraphs(s)))
    dots = [shape.text_frame.text for shape in _shapes(slide)
            if shape.shape_type == MSO_SHAPE_TYPE.AUTO_SHAPE and shape.auto_shape_type == MSO_AUTO_SHAPE_TYPE.OVAL]
    assert sorted(dots) == [row[0].text for row in risks.rows]


@pytest.mark.parametrize("crowd", [3, 5])
def test_dots_in_a_crowded_cell_stay_apart_and_inside_it(crowd):
    report = V2_RUNS[TELESALES]
    memo = report.executive_memo
    risks = [RiskRating(risk=" ".join(r.risk.split()[:6]), likelihood="medium", impact="high",
                        control=" ".join(r.mitigation.split()[:12])) for r in memo.risks_and_mitigations[:crowd]]
    memo = memo.model_copy(update={"risks_and_mitigations": memo.risks_and_mitigations[:crowd]})
    deck = report.deck_outline.model_copy(update={"exhibits": DeckExhibits(risks=risks)})
    report = report.model_copy(update={"executive_memo": memo, "deck_outline": deck})
    slide = next(s for s in _open(report).slides if any(p == "Likelihood" for p in _paragraphs(s)))
    dots = [s for s in _shapes(slide) if s.shape_type == MSO_SHAPE_TYPE.AUTO_SHAPE
            and s.auto_shape_type == MSO_AUTO_SHAPE_TYPE.OVAL]
    cells = [s for s in _shapes(slide) if s.shape_type == MSO_SHAPE_TYPE.AUTO_SHAPE
             and s.auto_shape_type == MSO_AUTO_SHAPE_TYPE.RECTANGLE and not s.text_frame.text]
    assert len(dots) == crowd
    assert any(all(c.left <= d.left and d.left + d.width <= c.left + c.width
                   and c.top <= d.top and d.top + d.height <= c.top + c.height for d in dots) for c in cells)
    for i, a in enumerate(dots):
        for b in dots[i + 1:]:
            apart = (a.left + a.width <= b.left or b.left + b.width <= a.left
                     or a.top + a.height <= b.top or b.top + b.height <= a.top)
            assert apart, (a.text_frame.text, b.text_frame.text)


def test_a_continued_table_repeats_its_header_and_keeps_every_row():
    deck = deck_context(V2_RUNS[TELESALES])
    actions = next(s for s in deck.slides if s.exhibit is not None and s.exhibit.kind == "table")
    long = replace(actions.exhibit, rows=actions.exhibit.rows * 8, lead_row=None)
    pages = plan_pages(replace(deck, slides=[replace(actions, exhibit=long)], appendix=[]))
    body = [p for p in pages if p.kind == "body"]
    assert len(body) > 1 and all(p.cont for p in body[1:])
    printed = [row for p in body for role, block in p.pieces if role == "exhibit" for row in block.rows]
    assert printed == long.rows
    assert all(block.headers == long.headers for p in body for role, block in p.pieces if role == "exhibit")
    assert all(p.step == (1.0, 1.0) for p in body)


def test_each_page_takes_a_step_of_the_pdf_deck_s_fitting():
    pages = plan_pages(deck_context(V2_RUNS[TELESALES]))
    assert all(p.step in FITS or p.step == (0.92, 0.8) for p in pages if p.kind in ("summary", "body"))


# --- A file PowerPoint opens ---------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(V2_RUNS))
def test_every_coordinate_is_a_whole_emu(name):
    """PowerPoint refuses a file with fractional drawing coordinates; python-pptx writes them without complaint."""
    fractional = []
    with zipfile.ZipFile(BytesIO(build_pptx_report(_labelled(V2_RUNS[name])))) as archive:
        for part in archive.namelist():
            if part.startswith("ppt/slides/") and part.endswith(".xml"):
                xml = archive.read(part).decode("utf-8")
                fractional += [f"{part}: {m}" for m in re.findall(r'\b(?:x|y|cx|cy|w|h|pos|marL|indent)="-?\d+\.\d+"', xml)]
    assert not fractional, fractional[:5]


@pytest.mark.parametrize("name", sorted(V2_RUNS))
def test_every_shape_stays_on_the_slide(name):
    presentation = _open(_labelled(V2_RUNS[name]))
    width, height = _e(SLIDE_W), _e(SLIDE_H)
    for number, slide in enumerate(presentation.slides, start=1):
        for shape in _shapes(slide):
            left, top, w, h = shape.left, shape.top, shape.width, shape.height
            if round(shape.rotation) % 180 == 90:  # turned about its centre
                left, top, w, h = left + (w - h) // 2, top + (h - w) // 2, h, w
            assert left >= 0 and top >= 0, (number, shape.name)
            assert left + w <= width and top + h <= height, (number, shape.name, Emu(left + w).inches, Emu(top + h).inches)


def test_the_deck_is_set_in_calibri_in_the_accent():
    runs = list(_runs(_open(V2_RUNS[TELESALES])))
    assert {run.font.name for run in runs} <= {FONT, MARK_FONT}
    assert any(run.font.color.rgb == ACCENT for run in runs)


def test_a_sparse_report_still_builds():
    sparse = FinalConsultingReport(business_input=BusinessProblemInput(
        problem="Should we enter Vietnam?", budget="Not specified", geography="Vietnam",
        target_customers="Not specified", constraints="Not specified", expected_output="A recommendation"))
    assert len(_open(sparse).slides) >= 1


# --- The API ------------------------------------------------------------------------------------


def test_the_api_exports_the_deck_as_pptx(api_client):
    from api.main import _demo_runs
    from core.demo_runs import slugify

    run = next(run for run in _demo_runs() if run.report.deck_outline is not None)
    response = api_client.get(f"/api/runs/demo:{slugify(run.name)}/export.pptx")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/vnd.openxmlformats-officedocument.presentationml")
    assert re.search(r'filename="[a-z0-9-]+_deck_\d{4}-\d{2}-\d{2}\.pptx"', response.headers["content-disposition"])
    assert len(Presentation(BytesIO(response.content)).slides) > 2


def test_a_run_without_a_storyline_has_no_pptx(api_client, monkeypatch):
    import api.main as api

    report = V2_RUNS[TELESALES].model_copy(update={"deck_outline": None})
    monkeypatch.setattr(api, "_report_for_export", lambda run_id, visitor: report)
    response = api_client.get("/api/runs/demo:anything/export.pptx")
    assert response.status_code == 409
    assert "storyline" in response.json()["detail"]
