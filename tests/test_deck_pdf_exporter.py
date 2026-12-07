"""The deck as a PDF, offline.

The deck's content is built from the memo's context, so most of what matters
is checked without native libraries: the two documents make the same claims
in the same order, one exhibit per body page, nothing cut, and the deck draws
what the memo writes as prose. Rendering tests skip unless the `renders`
probe (conftest.py) succeeds."""

from __future__ import annotations

import re
from dataclasses import replace
from io import BytesIO
from pathlib import Path

import pytest
from markupsafe import escape

from core.demo_runs import load_demo_runs, slugify
from core.schemas import DeckExhibits, FinalConsultingReport, RiskRating
from utils import deck_pdf_exporter
from utils.deck_pdf_exporter import (CALLOUT_PAGES, FITS, SIDE_LINES, STORYLINE_IDS, VISUAL_SHARE, Slide, _deck_html,
                                     build_deck_html, build_deck_pdf, deck_context, deck_text, fit_slides, harvey_ball,
                                     measure_deck, risk_matrix_svg, slide_words, summary_words)
from utils.pdf_exporter import Block, render_document, report_context

ROOT = Path(__file__).resolve().parent.parent
V2_RUNS = {run.name: run.report for run in load_demo_runs(ROOT / "examples" / "eval_baselines" / "v2-routed-haiku-5-5" / "runs")}
TELESALES = "AI Quality Control for Telesales Calls"


def _words(text: str, budget: int) -> str:
    return " ".join(str(text).split()[:budget])


def _within_budgets(report: FinalConsultingReport) -> FinalConsultingReport:
    """A recorded run with every printed field cut to its word budget: what a run that keeps its budgets prints."""
    memo = report.executive_memo
    memo = memo.model_copy(update={
        "recommendation": _words(memo.recommendation, 80),
        "rationale": [_words(t, 40) for t in memo.rationale[:3]],
        "expected_impact": [_words(t, 25) for t in memo.expected_impact[:3]],
        "risks_and_mitigations": [r.model_copy(update={k: _words(getattr(r, k), 25) for k in ("risk", "why_it_matters", "mitigation")})
                                  for r in memo.risks_and_mitigations[:5]],
        "priority_actions": [a.model_copy(update={"action": _words(a.action, 25), "success_metric": _words(a.success_metric, 25)})
                             for a in memo.priority_actions[:6]],
        "decision_roadmap": [_words(t, 40) for t in memo.decision_roadmap[:4]],
    })
    deck = report.deck_outline
    deck = deck.model_copy(update={
        "governing_thought": _words(deck.governing_thought, 30),
        "decisions_requested": [_words(t, 20) for t in deck.decisions_requested[:4]],
        "slides": [s.model_copy(update={"action_title": _words(s.action_title, 15), "so_what": _words(s.so_what, 20),
                                        "key_bullets": [_words(b, 20) for b in s.key_bullets[:3]]}) for s in deck.slides],
    })
    update = {"executive_memo": memo, "deck_outline": deck, "decision_roadmap": memo.decision_roadmap}
    if report.insight_synthesis is not None:
        update["insight_synthesis"] = report.insight_synthesis.model_copy(
            update={"key_insights": [_words(t, 40) for t in report.insight_synthesis.key_insights[:5]]})
    if report.options_evaluation is not None:
        update["options_evaluation"] = report.options_evaluation.model_copy(
            update={"decisive_tradeoff": _words(report.options_evaluation.decisive_tradeoff, 30)})
    return report.model_copy(update=update)


def _exactly(text: str, budget: int) -> str:
    """The text's first words, padded to exactly the budget: a label at its longest."""
    words = str(text).split()[:budget]
    return " ".join(words + ["figure"] * (budget - len(words)))


def _labelled(report: FinalConsultingReport) -> FinalConsultingReport:
    """A recorded run with the second stage's labels, each at its full
    word budget and matching the memo's risks one for one: what a storyline
    written to the current prompt can print at most."""
    memo = report.executive_memo
    levels = ["high", "medium", "low"]
    exhibits = DeckExhibits(
        risks=[RiskRating(risk=_exactly(r.risk, 6), likelihood=levels[i % 3], impact=levels[(i + i // 3) % 3],
                          control=_exactly(r.mitigation, 12)) for i, r in enumerate(memo.risks_and_mitigations)])
    deck = report.deck_outline
    slides = [s.model_copy(update={"key_bullets": [_exactly(b, 8) for b in (s.key_bullets * 3)[:3]]}) for s in deck.slides]
    return report.model_copy(update={"deck_outline": deck.model_copy(update={"exhibits": exhibits, "slides": slides})})


# --- Content, every recorded v2 run ------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(V2_RUNS))
def test_the_deck_and_the_memo_make_the_same_argument(name):
    report = V2_RUNS[name]
    memo, deck = report_context(report), deck_context(report)
    assert deck.title == memo.title
    assert deck.summary_title == memo.lead
    assert [s.title for s in deck.slides if s.key in STORYLINE_IDS] == [s.heading for s in memo.sections]
    assert [p.claim for p in deck.points] == [p.claim for p in memo.points]
    assert all(deck.point_targets), "every claim on the summary page points to the page that argues it"


@pytest.mark.parametrize("name", sorted(V2_RUNS))
def test_one_exhibit_per_body_page_and_the_rest_in_the_appendix(name):
    report = V2_RUNS[name]
    memo, deck = report_context(report), deck_context(report)
    body = [b.title for s in memo.sections for b in s.blocks if b.kind in ("table", "chart")]
    # The deck also draws exhibits of its own (the evidence, the pillars, the gates); every memo exhibit is
    # either on its page or in the appendix, once
    shown = [s.exhibit.title for s in deck.slides if s.exhibit is not None and s.exhibit.title in body]
    moved = [s.exhibit.title for s in deck.appendix if s.key.split("-")[0] in STORYLINE_IDS]
    assert sorted(shown + moved) == sorted(body)
    economics = next(s for s in deck.slides if s.key == "economics")
    assert economics.exhibit.kind == "chart" and economics.figures  # the curve, with the key figures beside it


@pytest.mark.parametrize("name", sorted(V2_RUNS))
def test_the_deck_never_cuts_text_and_ends_with_the_decisions(name):
    report = V2_RUNS[name]
    html = build_deck_html(report)
    assert ("..." in html) <= ("..." in report.model_dump_json())
    deck = deck_context(report)
    assert deck.slides[-1].key == "decisions"
    assert deck.slides[-1].main[0].items == deck.decisions
    memo = {s.key: s for s in report_context(report).sections}
    gates = [b.items for b in memo["next_steps"].blocks if b.kind == "list"] if "next_steps" in memo else []
    tracks = [_rejoined(s.exhibit) for s in deck.slides if s.exhibit is not None and s.exhibit.kind == "track"]
    assert tracks == [[g.lower() for g in items] for items in gates], "the gates are drawn once, whole"
    pillars = next(s.exhibit for s in deck.slides if s.key == "recommendation")
    outcomes = next(memo["recommendation"].blocks[i + 1].items for i, b in enumerate(memo["recommendation"].blocks)
                    if b.kind == "subhead" and b.text == "What it should achieve")
    assert _rejoined(pillars) == [o.lower() for o in outcomes]
    # Every slide's title is printed twice: as itself, and as the title of any page it continues onto
    for slide in [*deck.slides, *deck.appendix]:
        assert html.count(f"<h2>{slide.title}, cont.</h2>".replace("&", "&amp;").replace("'", "&#39;")) >= 1, slide.title


def _rejoined(block: Block) -> list[str]:
    """A diagram's columns as the list they were drawn from, each label put back
    before its text, in lower case (a column's text starts with a capital)."""
    return [(f"{label}: {text}" if label else text).lower() for label, text in zip(block.headers, block.items)]


def test_the_side_column_keeps_only_what_fits():
    long = Block("list", items=[" ".join(["word"] * 50)] * 4)  # four lists of 50 words: too tall
    slide = Slide("next_steps", "Title", side=[Block("subhead", text="Decision gates"), long])
    deck_pdf_exporter._fit_side(slide)
    assert slide.wide and slide.side == [] and [b.kind for b in slide.below] == ["subhead", "list"]
    short = Slide("options", "Title", side=[Block("p", text="Two words.")])
    deck_pdf_exporter._fit_side(short)
    assert not short.wide and short.below == [] and len(short.side) == 1
    assert SIDE_LINES >= 20


@pytest.mark.parametrize("name", sorted(V2_RUNS))
def test_a_run_within_its_word_budgets_keeps_body_pages_short(name):
    """Every field at its full budget: the longest pages a run can print. A
    chart page stays within what strategy-firm chart pages carry (about 110
    words) and the summary within an executive summary (about 250)."""
    deck = deck_context(_within_budgets(V2_RUNS[name]))
    words = {s.key: slide_words(s) for s in deck.slides}
    assert max(words.values()) <= 260, words
    assert all(slide_words(s) <= 110 for s in deck.slides if s.exhibit is not None and s.exhibit.kind == "chart"), words
    assert summary_words(deck) <= 250


@pytest.mark.parametrize("name", sorted(V2_RUNS))
def test_most_body_pages_are_drawn_not_written(name):
    """At least 60% of body pages are charts, diagrams or tables of figures or marks."""
    measure = measure_deck(V2_RUNS[name])
    assert measure.visual / measure.pages >= VISUAL_SHARE, measure


@pytest.mark.parametrize("name", sorted(V2_RUNS))
def test_the_deck_leaves_the_so_what_to_the_memo(name):
    report = V2_RUNS[name]
    html = build_deck_html(report)
    standfirsts = [s.standfirst for s in report_context(report).sections if s.standfirst]
    assert standfirsts, "the memo prints its so-what lines"
    assert not [t for t in standfirsts if escape(t) in html]


def test_the_evidence_page_shows_what_the_analysis_settled():
    report = V2_RUNS[TELESALES]
    statuses = report.insight_synthesis.hypothesis_support_status
    slide = next(s for s in deck_context(report).slides if s.key == "evidence")
    assert slide.visual and slide.exhibit.headers == ["Hypothesis", "Evidence so far"]
    assert len(slide.exhibit.rows) <= deck_pdf_exporter.EVIDENCE_ROWS
    assert all(row[1].mark is not None for row in slide.exhibit.rows)
    settled = [s for s in statuses if s.status != "inconclusive"]
    if settled:
        assert {row[1].text for row in slide.exhibit.rows} <= {"Supported", "Partly supported", "Not supported"}
    assert sum(int(f.value) for f in slide.figures) == len(statuses)  # every hypothesis is counted beside the table
    assert slide.note.startswith(f"All {len(statuses)} hypotheses")


def test_the_evidence_page_ranks_root_causes_when_the_run_diagnosed_one():
    from core.schemas import RootCauseDriver, RootCauseOutput

    cause = RootCauseOutput(symptom="Renewals fell 8 points.", driver_tree=[
        RootCauseDriver(driver="Price rise at renewal", likelihood="medium"),
        RootCauseDriver(driver="Agents skip the renewal call", likelihood="high"),
        RootCauseDriver(driver="Competitor discounts", likelihood="low"),
    ])
    slide = next(s for s in deck_context(V2_RUNS[TELESALES].model_copy(update={"root_cause": cause})).slides
                 if s.key == "evidence")
    assert [row[0].text for row in slide.exhibit.rows] == ["Agents skip the renewal call", "Price rise at renewal",
                                                          "Competitor discounts"]
    assert [row[1].text for row in slide.exhibit.rows] == ["High", "Medium", "Low"]


def test_option_scores_are_harvey_balls_and_the_total_stays_a_number():
    report = V2_RUNS[TELESALES]
    evaluation = report.options_evaluation
    table = next(s for s in deck_context(report).slides if s.key == "options").exhibit
    assert table.lead_row == 0 and table.mark_columns == set(range(1, len(evaluation.criteria) + 1))
    for row, option in zip(table.rows, sorted(evaluation.options, key=lambda o: o.rank)):
        assert all(cell.mark is not None and cell.text == "" for cell in row[1:-1])
        assert row[-1].text == f"{option.weighted_score:.2f}"


def test_a_harvey_ball_is_drawn_from_a_number():
    assert "stroke-dasharray" in harvey_ball(None)  # not yet known
    assert harvey_ball(1.0).count("<circle") == 2 and "<path" not in harvey_ball(1.0)
    assert "<path" not in harvey_ball(0.0)
    assert " 0 1 1 " in harvey_ball(0.75) and " 0 0 1 " in harvey_ball(0.25)  # large arc only past half


def test_a_label_heads_its_column_only_when_it_is_short():
    split = deck_pdf_exporter._split_label
    assert split("Gate 1 (day 30): pass if the quote is below 25,000 THB") == ("Gate 1 (day 30)", "Pass if the quote is below 25,000 THB")
    assert split("Financial: caps cash at risk") == ("Financial", "Caps cash at risk")
    long = "If the pilot misses its conversion target by month three: stop"
    assert split(long) == ("", long)
    assert split("No label here") == ("", "No label here")


# --- The second stage: labels from the storyline -------------------------------------


@pytest.mark.parametrize("name", sorted(V2_RUNS))
def test_with_ratings_the_risks_are_a_matrix_and_the_rest_is_the_memo_s(name):
    """The ratings add the matrix; the recommendation, first actions and gates
    stay as the memo writes them, which an evaluation preferred."""
    plain, report = V2_RUNS[name], _labelled(_within_budgets(V2_RUNS[name]))
    pages = {s.key: s for s in deck_context(report).slides}
    labels = report.deck_outline.exhibits
    matrix = pages["risks"].exhibit
    assert matrix.kind == "matrix"
    assert [row[0].text for row in matrix.rows] == [str(n) for n in range(1, len(labels.risks) + 1)]
    assert matrix.svg.count("<circle") == len(labels.risks), "one numbered dot per risk"
    before = {s.key: s for s in deck_context(_within_budgets(plain)).slides}
    for key in ("recommendation", "next_steps", "decisions"):
        assert pages[key].exhibit == before[key].exhibit and pages[key].main == before[key].main, key


@pytest.mark.parametrize("name", sorted(V2_RUNS))
def test_with_ratings_at_their_budgets_the_risk_page_stays_within_the_reading_deck_norm(name):
    """Every field and label at its full budget: the risk page, the one the
    labels draw, stays inside the middle half of strategy-firm reading decks
    (84-160 words a page), callouts included."""
    deck = deck_context(_labelled(_within_budgets(V2_RUNS[name])))
    words = {s.key: slide_words(s) for s in deck.slides}
    assert words["risks"] <= 160, words


def test_ratings_that_do_not_match_the_memo_fall_back_to_its_table():
    report = _labelled(V2_RUNS[TELESALES])
    labels = report.deck_outline.exhibits
    short = labels.model_copy(update={"risks": labels.risks[:-1]})
    deck = deck_context(report.model_copy(update={"deck_outline": report.deck_outline.model_copy(update={"exhibits": short})}))
    pages = {s.key: s for s in deck.slides}
    assert pages["risks"].exhibit.headers == ["Risk", "Control"]


@pytest.mark.parametrize("name", sorted(V2_RUNS))
def test_callouts_print_only_from_a_storyline_written_with_them(name):
    """A storyline written before the callouts has 20-word bullets: they stay
    out of the deck. With labels, the callouts print beside the exhibits that
    hold their facts, at most three, and nowhere else."""
    def callouts(deck) -> dict[str, list[str]]:
        return {s.key: b.items for s in deck.slides for b in [*s.side, *s.below] if b.kind == "callouts"}

    assert callouts(deck_context(V2_RUNS[name])) == {}
    report = _labelled(V2_RUNS[name])
    printed = callouts(deck_context(report))
    storyline = {s.slide_id: s.key_bullets for s in report.deck_outline.slides}
    assert printed and set(printed) <= set(CALLOUT_PAGES)
    for key, items in printed.items():
        assert items == storyline[STORYLINE_IDS[key]][:3]


def test_the_risk_matrix_is_drawn_from_the_ratings_never_from_their_text():
    ratings = [RiskRating(risk="<script>x</script>", likelihood="high", impact="high", control="c"),
               RiskRating(risk="Two", likelihood="high", impact="high", control="c"),
               RiskRating(risk="Three", likelihood="low", impact="medium", control="c")]
    svg = str(risk_matrix_svg(ratings))
    assert "script" not in svg and "Two" not in svg
    assert svg.count("<circle") == 3 and ">1</text>" in svg and ">3</text>" in svg
    report = _labelled(V2_RUNS[TELESALES])
    labels = report.deck_outline.exhibits
    risky = [r.model_copy(update={"risk": "<b>bold</b>"}) for r in labels.risks]
    html = build_deck_html(report.model_copy(update={"deck_outline": report.deck_outline.model_copy(
        update={"exhibits": labels.model_copy(update={"risks": risky})})}))
    assert "<b>bold</b>" not in html and "&lt;b&gt;bold&lt;/b&gt;" in html


def test_the_deck_as_text_reads_its_drawings():
    text = deck_text(_labelled(V2_RUNS[TELESALES]))
    assert "<svg" not in text and "<" not in text.replace("<=", "")
    assert " of 5" in text, "option scores, which the deck draws as balls"
    assert "Matrix: 1 " in text and "likelihood high" in text
    assert "## Appendix" in text
    deck = deck_context(_labelled(V2_RUNS[TELESALES]))
    for slide in deck.slides:
        assert f"## {slide.title}" in text


def test_agent_text_is_escaped_in_the_deck():
    report = V2_RUNS[TELESALES]
    outline = report.deck_outline.model_copy(update={"governing_thought": "<script>alert(1)</script> & more"})
    html = build_deck_html(report.model_copy(update={"deck_outline": outline}))
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


# --- Rendering ----------------------------------------------------------------------------------


@pytest.fixture(scope="session")
def rendered_deck(renders):
    pypdf = pytest.importorskip("pypdf")
    report = V2_RUNS[TELESALES]
    return report, pypdf.PdfReader(BytesIO(build_deck_pdf(report)))


def test_the_deck_is_a_16_by_9_document_with_an_outline(rendered_deck):
    report, reader = rendered_deck
    box = reader.pages[0].mediabox
    assert abs(float(box.width) / float(box.height) - 16 / 9) < 0.01
    titles = [item.title for item in reader.outline if not isinstance(item, list)]
    deck = deck_context(report)
    assert titles[0] == "Summary"
    assert titles[1: 1 + len(deck.slides)] == [s.title for s in deck.slides]
    assert "Appendix" in titles
    text = "".join(page.extract_text() for page in reader.pages)
    assert "".join(deck.title.split()) in "".join(text.split())


def test_every_font_in_the_deck_is_embedded(rendered_deck):
    _, reader = rendered_deck
    for page in reader.pages:
        for font in (page["/Resources"].get("/Font") or {}).values():
            font = font.get_object()
            descriptor = (font["/DescendantFonts"][0].get_object() if "/DescendantFonts" in font else font)["/FontDescriptor"]
            assert any(key in descriptor for key in ("/FontFile", "/FontFile2", "/FontFile3")), font["/BaseFont"]


@pytest.mark.parametrize("labelled", [False, True], ids=["first-stage", "labels"])
@pytest.mark.parametrize("name", sorted(V2_RUNS))
def test_within_its_budgets_each_body_slide_is_one_page(renders, name, labelled):
    """Cover, summary, then one page per body slide: nothing runs onto a
    continuation page. Each page is fitted to its slide (fit_slides): within
    its budgets every page has a step that keeps it on one page, and short
    pages grow past the design size."""
    pypdf = pytest.importorskip("pypdf")
    report = _within_budgets(V2_RUNS[name])
    report = _labelled(report) if labelled else report
    deck = fit_slides(deck_context(report))
    assert all(slide.fit is not None for slide in deck.slides), [(s.key, s.fit) for s in deck.slides]
    assert deck.summary_fit is not None
    assert sum(slide.fit > (1.0, 1.0) for slide in deck.slides) >= len(deck.slides) // 2
    reader = pypdf.PdfReader(BytesIO(render_document(_deck_html(deck)).write_pdf()))
    starts = [reader.get_destination_page_number(item) for item in reader.outline if not isinstance(item, list)]
    assert starts[: len(deck.slides) + 2] == list(range(1, len(deck.slides) + 3)), starts  # summary at page 2


def test_the_fit_steps_grow_and_keep_the_type_under_the_title():
    types, spaces = zip(*FITS)
    assert list(types) == sorted(types) and list(spaces) == sorted(spaces)
    assert (1.0, 1.0) in FITS
    assert max(types) <= 1.2  # the lead paragraph, 15 pt at design size, stays under the 20 pt title


def test_a_page_s_fit_is_set_on_that_page_only():
    deck = deck_context(V2_RUNS[TELESALES])
    assert 'style="--type' not in build_deck_html(V2_RUNS[TELESALES])  # the design size, unfitted
    first = deck.slides[0]
    fitted = replace(deck, slides=[replace(first, fit=(1.1, 1.7)), *deck.slides[1:]], summary_fit=(1.05, 1.35))
    html = _deck_html(fitted)
    assert f'id="slide-{first.key}" style="--type: 1.1; --space: 1.7"' in html
    assert 'id="slide-summary" style="--type: 1.05; --space: 1.35"' in html
    assert html.count('style="--type') == 2


# --- API ------------------------------------------------------------------------------------


def _demo_slug() -> str:
    from api.main import _demo_runs

    return slugify(_demo_runs()[0].name)


def test_the_api_exports_the_deck_as_pdf(api_client, renders):
    response = api_client.get(f"/api/runs/demo:{_demo_slug()}/deck.pdf")
    assert response.status_code == 200, response.text
    assert response.content.startswith(b"%PDF")
    assert re.search(r'filename="[a-z0-9-]+_deck_\d{4}-\d{2}-\d{2}\.pdf"', response.headers["content-disposition"])


def test_a_run_without_a_storyline_has_no_deck(api_client, monkeypatch):
    import api.main as api

    report = V2_RUNS[TELESALES].model_copy(update={"deck_outline": None})
    monkeypatch.setattr(api, "_report_for_export", lambda run_id, visitor: report)
    response = api_client.get("/api/runs/demo:anything/deck.pdf")
    assert response.status_code == 409
    assert "storyline" in response.json()["detail"]

