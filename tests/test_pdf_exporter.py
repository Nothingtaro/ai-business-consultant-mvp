"""The decision memo PDF, offline.

Building the report's content and HTML needs no native libraries and runs
over every recorded run. Rendering needs WeasyPrint and Pango: those tests
use the `renders` fixture (conftest.py), which skips them unless a render
succeeds in a child process first."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path
from datetime import date
from types import SimpleNamespace

import pytest

from core.demo_runs import load_demo_runs, slugify
from core.schemas import BusinessProblemInput, ConversationReply, FinalConsultingReport
from utils import pdf_exporter
from utils.pdf_exporter import (ASSETS_DIR, STATUS, build_pdf_report, build_report_html, cash_curve_svg, render_pdf,
                                report_context, tornado_svg)

ROOT = Path(__file__).resolve().parent.parent
RUN_DIRS = [ROOT / "examples" / "runs", *sorted((ROOT / "examples" / "eval_baselines").glob("*/runs"))]
RUNS = [(f"{directory.parent.name}/{run.name}", run.report)
        for directory in RUN_DIRS for run in load_demo_runs(directory) if run.report.conversation_reply is None]
V2_RUNS = {run.name: run.report for run in load_demo_runs(ROOT / "examples" / "eval_baselines" / "v2-routed-haiku-5-5" / "runs")}

# Words without SARA AM (U+0E33): text extraction maps that vowel's glyph
# cluster loosely, a known limitation.
THAI_WORDS = ("บริษัท|ควร|เริ่ม|โครงการ|ขนาด|เล็ก|ก่อน|ตัดสินใจ|ลงทุน|เต็ม|รูปแบบ|เพราะ|ต้นทุน|รวม|สูง|กว่า|"
              "งบประมาณ|ที่|ได้รับ|อนุมัติ|และ|ยัง|ไม่มี|ข้อมูล|ยืนยัน|ราคา|ลูกค้า|ยินดี|จ่าย|ความ|ของ|การ|"
              "ถอด|เสียง|ภาษา|ไทย|หรือ|ฐาน|ทาง|กฎหมาย|ส่วน|บุคคล").split("|")


def _sparse(problem: str) -> FinalConsultingReport:
    return FinalConsultingReport(business_input=BusinessProblemInput(
        problem=problem, budget="Not specified", geography="Vietnam", target_customers="Not specified",
        constraints="Not specified", expected_output="A recommendation"))


class _Text(HTMLParser):
    """The text nodes a reader sees: no style sheet, no markup."""

    def __init__(self) -> None:
        super().__init__()
        self.nodes: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        self._skip += tag == "style"

    def handle_endtag(self, tag):
        self._skip -= tag == "style"

    def handle_data(self, data):
        if not self._skip and data.strip():
            self.nodes.append(" ".join(data.split()))


def _text_nodes(html: str) -> list[str]:
    parser = _Text()
    parser.feed(html)
    return parser.nodes


# --- Content and HTML, every recorded run --------------------------------------------------


@pytest.mark.parametrize("name,report", RUNS, ids=[name for name, _ in RUNS])
def test_the_report_has_no_placeholders_run_notes_or_boilerplate(name, report):
    nodes = _text_nodes(build_report_html(report))
    text = " ".join(nodes)
    for internal in ("Partner Review", "Partner review", "Red Team", "Red team", "How This Request Was Handled",
                     "Critic", "critic score", "Working draft", "Not provided", "No dataset uploaded"):
        assert internal not in text, internal
    placeholders = [n for n in nodes if re.fullmatch(r"[a-z0-9]+(?:_[a-z0-9]+)+", n)]
    assert placeholders == []


@pytest.mark.parametrize("name,report", RUNS, ids=[name for name, _ in RUNS])
def test_sections_and_exhibits_are_numbered_in_reading_order(name, report):
    context = report_context(report)
    assert [s.number for s in context.sections] == [str(i) for i in range(1, len(context.sections) + 1)]
    assert [s.number for s in context.appendices] == [chr(ord("A") + i) for i in range(len(context.appendices))]
    exhibits = [b for s in context.sections + context.appendices for b in s.blocks if b.kind in ("table", "chart")]
    assert [b.number for b in exhibits] == list(range(1, len(exhibits) + 1))
    assert all(b.title for b in exhibits)
    assert all(s.heading and s.label for s in context.sections + context.appendices)


@pytest.mark.parametrize("name", sorted(V2_RUNS))
def test_the_summary_states_the_answer_then_the_body_headings_in_order(name):
    report = V2_RUNS[name]
    context = report_context(report)
    assert context.lead == " ".join(report.deck_outline.governing_thought.split())
    argued = [s for s in context.sections if s.standfirst]
    assert [(p.claim, p.text) for p in context.points] == [(s.heading, s.standfirst) for s in argued]
    assert len(argued) >= 5  # the storyline heads the whole body
    words = len(" ".join([context.lead, *(f"{p.claim} {p.text}" for p in context.points), *context.decisions]).split())
    assert words <= 450, words  # one page that can be read alone


def test_the_summary_carries_the_key_figures_marked_by_provenance():
    context = report_context(V2_RUNS["Delivery-Only Matcha Shop in Bangkok"])
    assert [f.label for f in context.figures][:1] == ["Customers needed to break even"]
    assert all(f.illustrative for f in context.figures)  # assumption-led: no uploaded data


@pytest.mark.parametrize("name", sorted(V2_RUNS))
def test_the_body_argues_and_the_appendix_holds_context_plan_and_method(name):
    context = report_context(V2_RUNS[name])
    assert [s.key for s in context.sections] == ["evidence", "economics", "options", "recommendation", "risks",
                                                 "next_steps"]
    assert [s.key for s in context.appendices][:3] == ["context", "assumptions", "action_plan"]


def test_the_cover_says_what_the_memo_is_and_how_it_was_made():
    report = V2_RUNS["AI Quality Control for Telesales Calls"]
    context = report_context(report, run_id="run-123", prepared_on=date(2026, 12, 7))
    assert context.status == STATUS == "Draft for discussion"
    assert context.title == report.deck_outline.slide_by_id("cover").action_title.rstrip(".")
    assert context.date == "7 December 2026" and context.created == "2026-12-07"
    note = " ".join(context.use_note)
    assert "others should not rely on it" in note and "not legal, tax or accounting advice" in note
    assert "with Claude Haiku 5.5 on 7 December 2026" in note
    assert "code computed every financial figure" in note
    assert "No consultant has reviewed this document." in note
    assert "Appendix B" in note  # where the assumptions are
    assert note.endswith("Run reference: run-123")
    assert context.ai_statement in context.use_note


def test_exhibits_built_on_assumptions_carry_a_sticker():
    context = report_context(V2_RUNS["Delivery-Only Matcha Shop in Bangkok"])
    exhibits = {b.title: b for s in context.sections + context.appendices for b in s.blocks if b.kind in ("table", "chart")}
    assert exhibits["Scenario economics"].sticker == "Illustrative"
    assert exhibits["Scenario economics"].unit
    assert exhibits["Which assumptions move break-even most"].sticker == "Illustrative"
    assert exhibits["Options scored against the decision criteria"].sticker == ""  # judgements, computed totals
    assert exhibits["Hypotheses and the evidence so far"].sticker == "Preliminary"


def test_a_chat_reply_is_not_a_report():
    reply = _sparse("Hi there").model_copy(update={"conversation_reply": ConversationReply(reply="Hello!")})
    with pytest.raises(ValueError):
        report_context(reply)


def test_a_sparse_report_still_builds():
    context = report_context(_sparse("Should we enter Vietnam?"))
    assert context.title == "Should we enter Vietnam?"
    assert context.lang == "en"


def test_without_a_price_the_economics_shows_no_engine_figures():
    """A case the unit-economics engine cannot model (no price) prints none of
    its empty outputs: no payback in month 1, no funding need of zero."""
    from core.economics_intake import normalise_economics
    from core.financial_engine import build_scenario_set

    report = V2_RUNS["Delivery-Only Matcha Shop in Bangkok"]
    empty = build_scenario_set(normalise_economics(None))
    report = report.model_copy(update={
        "financial_model": empty,
        "financial_assumptions": report.financial_assumptions.model_copy(update={"financial_model": empty})})
    context = report_context(report)
    assert context.figures == []
    economics = next(s for s in context.sections if s.key == "economics")
    assert [b.kind for b in economics.blocks] == ["p"]
    assert economics.blocks[0].text == report.executive_memo.financial_implications.strip()


def test_thai_text_marks_the_document_thai():
    assert report_context(_sparse("เราควรเปิดร้านใหม่ที่เชียงใหม่หรือไม่")).lang == "th"


def test_agent_text_is_escaped_never_markup():
    html = build_report_html(_sparse('Enter Vietnam? <script>alert(1)</script><img src="http://x/y.png">'))
    assert "<script" not in html and "<img" not in html
    assert "&lt;script&gt;" in html


def test_chart_labels_are_escaped():
    bar = SimpleNamespace(driver="costs.<b>bold</b>", low_value=10.0, high_value=30.0)
    svg = str(tornado_svg([bar], 20.0))
    assert "<b>" not in svg and "&lt;b&gt;" in svg
    line = SimpleNamespace(cumulative_cash=-100.0)
    svg = str(cash_curve_svg([("<i>Base</i>", SimpleNamespace(lines=[line, line]))]))
    assert "<i>" not in svg and "&lt;i&gt;" in svg


def test_a_flat_cash_curve_is_not_drawn():
    flat = SimpleNamespace(lines=[SimpleNamespace(cumulative_cash=0.0)] * 12)
    assert cash_curve_svg([("Base", flat)]) is None


def test_every_cash_curve_stays_inside_the_plot():
    """The axis reaches the highest and lowest values, so no line or end label is clipped at the top."""
    curve = SimpleNamespace(lines=[SimpleNamespace(cumulative_cash=v) for v in (1e6, 12e6, 31.5e6)])
    svg = str(cash_curve_svg([("High", curve)]))
    ys = [float(pair.split(",")[1]) for pair in re.search(r'points="([^"]+)"', svg).group(1).split()]
    assert min(ys) >= 12  # the plot's top margin
    assert ">40M<" in svg and "High 31.5M" in svg


# --- Rendering ------------------------------------------------------------------------------


@pytest.fixture(scope="session")
def rendered(renders):
    pypdf = pytest.importorskip("pypdf")
    name = "AI Quality Control for Telesales Calls"
    report = V2_RUNS[name]
    return report, pypdf.PdfReader(BytesIO(build_pdf_report(report)))


def _plain(text: str) -> str:
    return "".join(text.split())


def test_the_pdf_has_a_sensible_length_and_says_what_the_run_found(rendered):
    report, reader = rendered
    assert 6 <= len(reader.pages) <= 25
    text = "\n".join(page.extract_text() for page in reader.pages)
    context = report_context(report)
    assert _plain(context.title) in _plain(text)
    assert _plain(context.lead) in _plain(text)  # in full: nothing is cut to fit
    assert ("..." in text) <= ("..." in report.model_dump_json())


def test_the_pdf_outline_lists_the_sections(rendered):
    report, reader = rendered
    titles = [item.title for item in reader.outline if not isinstance(item, list)]
    assert titles[0] == "Summary"
    assert len(titles) == 1 + len(report_context(report).sections) + len(report_context(report).appendices)


@pytest.mark.parametrize("name", sorted(V2_RUNS))
def test_the_body_fits_in_six_pages(renders, name):
    """Cover, one summary page, at most six body pages, then the appendix."""
    pypdf = pytest.importorskip("pypdf")
    reader = pypdf.PdfReader(BytesIO(build_pdf_report(V2_RUNS[name])))
    starts = {item.title: reader.get_destination_page_number(item) for item in reader.outline}
    assert starts["Summary"] == 1
    first_appendix = min(page for title, page in starts.items() if re.match(r"[A-Z] ", title))
    assert first_appendix - 2 <= 6, first_appendix - 2


def test_every_font_in_the_pdf_is_embedded(rendered):
    _, reader = rendered
    fonts = {}
    for page in reader.pages:
        for font in (page["/Resources"].get("/Font") or {}).values():
            font = font.get_object()
            descriptor = (font["/DescendantFonts"][0].get_object() if "/DescendantFonts" in font else font)["/FontDescriptor"]
            fonts[str(font["/BaseFont"])] = any(key in descriptor for key in ("/FontFile", "/FontFile2", "/FontFile3"))
    assert fonts and all(fonts.values()), fonts
    assert any("Plex" in name for name in fonts)


def test_thai_lines_break_between_words(renders):
    pypdf = pytest.importorskip("pypdf")
    text = "".join(THAI_WORDS)
    bounds, position = set(), 0
    for word in THAI_WORDS:
        position += len(word)
        bounds.add(position)
    css = (ASSETS_DIR / "report.css").read_text(encoding="utf-8")
    html = (f'<html lang="th"><style>{css} @page {{ margin: 20mm }}</style><body>'
            f'<p style="width: 60mm">{text}</p></body></html>')
    page = pypdf.PdfReader(BytesIO(render_pdf(html))).pages[0]
    lines = [line.strip() for line in page.extract_text().splitlines() if line.strip()]
    assert len(lines) >= 3 and "".join(lines) == text
    ends = [sum(len(line) for line in lines[: i + 1]) for i in range(len(lines) - 1)]
    assert all(end in bounds for end in ends), [(lines[i][-4:], end) for i, end in enumerate(ends) if end not in bounds]


def test_the_renderer_loads_only_the_report_assets(renders):
    import weasyprint
    from weasyprint.urls import FatalURLFetchingError

    fetcher = pdf_exporter._assets_only_fetcher(weasyprint)
    assert fetcher.fetch((ASSETS_DIR / "report.css").as_uri()).read().startswith(b"/*")
    for url in ((ROOT / "requirements.txt").as_uri(), (ASSETS_DIR / ".." / ".." / "README.md").as_uri(),
                "http://127.0.0.1:9/x.css", "https://example.com/font.ttf", "ftp://example.com/x"):
        with pytest.raises(FatalURLFetchingError):
            fetcher.fetch(url)
    with pytest.raises(pdf_exporter.PdfResourceError):  # a plain error, not WeasyPrint's BaseException
        render_pdf('<link rel="stylesheet" href="http://127.0.0.1:9/x.css"><p>x</p>')


# --- API ------------------------------------------------------------------------------------


def _demo_slug() -> str:
    from api.main import _demo_runs

    return slugify(_demo_runs()[0].name)


def test_the_api_exports_a_recorded_run_as_pdf(api_client, renders):
    response = api_client.get(f"/api/runs/demo:{_demo_slug()}/export.pdf")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/pdf"
    assert response.content.startswith(b"%PDF")
    assert re.search(r'filename="[a-z0-9-]+_decision-memo_\d{4}-\d{2}-\d{2}\.pdf"', response.headers["content-disposition"])


def test_the_api_answers_503_when_pdf_rendering_is_unavailable(api_client, monkeypatch):
    def unavailable(report, **kwargs):
        raise pdf_exporter.PdfUnavailableError("PDF export needs WeasyPrint and Pango.")

    monkeypatch.setattr(pdf_exporter, "build_pdf_report", unavailable)
    response = api_client.get(f"/api/runs/demo:{_demo_slug()}/export.pdf")
    assert response.status_code == 503
    assert "Pango" in response.json()["detail"]
