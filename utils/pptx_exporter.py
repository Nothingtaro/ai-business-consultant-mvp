"""The deck as an editable PowerPoint file, drawn from the PDF deck's own context.

`utils.deck_pdf_exporter.deck_context` decides what every page holds: the
cover, the summary, one body page per memo section with its action title and
one exhibit, the decisions page and the appendix. This module only draws that
in PowerPoint, so the editable copy says what the PDF says, page for page:
- tables are native tables; Harvey balls and status marks are glyphs in the
  cell, in the accent colour, so a reader can change a score by typing;
- the cash curve and the break-even sensitivity are native charts built from
  the engine's numbers, which a reader can restyle or re-plot;
- the risk matrix is drawn with shapes from the ratings, with each risk and
  its control in a table beside it; pillars and the gate track are columns.

Nothing is shortened. PowerPoint does not lay text out for the writer, so the
height of each block is estimated from the characters a line of Calibri holds
at its size. Each page takes the largest step of `FITS` whose estimate fits
the slide, as the PDF deck does with measured layout; a page that does not
fit even at the smallest step continues on a page titled ", cont.", with a
table's header repeated.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from datetime import date
from io import BytesIO

from lxml import etree
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION, XL_TICK_LABEL_POSITION
from pptx.enum.dml import MSO_LINE_DASH_STYLE
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, MSO_UNDERLINE, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Emu, Pt

from core.schemas import FinalConsultingReport
from utils.deck_pdf_exporter import FITS, DeckContext, Slide, deck_context
from utils.pdf_exporter import Block, Cell, Figure

PPTX_MIME_TYPE = "application/vnd.openxmlformats-officedocument.presentationml.presentation"

# The page, in inches: the PDF deck's 338.67 x 190.5 mm, its margins and its columns.
SLIDE_W, SLIDE_H = 13.333, 7.5
MARGIN = 0.63
BODY_TOP, BODY_BOTTOM = 1.34, SLIDE_H - MARGIN
BODY_H = BODY_BOTTOM - BODY_TOP
SIDE_W, GAP = 3.31, 0.47
FULL_W = SLIDE_W - 2 * MARGIN
MAIN_W = FULL_W - SIDE_W - GAP

# Calibri ships with every Office install, so the file lays out as designed
# wherever it opens. The marks are glyphs from a symbol font PowerPoint finds
# on Windows and substitutes elsewhere.
FONT = "Calibri"
MARK_FONT = "Segoe UI Symbol"
# Calibri sets about half its size per character on average; a little wide,
# so an estimate errs towards a smaller step or a continuation page, never
# towards text running off the slide.
CHAR_WIDTH = 0.52
LINE = 1.28  # line height as a multiple of the type size

ACCENT = RGBColor(0x0F, 0x5F, 0x5C)
ACCENT_SOFT = RGBColor(0x7F, 0xB5, 0xAF)
INK = RGBColor(0x21, 0x24, 0x27)
BODY = RGBColor(0x3A, 0x3F, 0x45)
MUTED = RGBColor(0x6B, 0x70, 0x78)
RULE = RGBColor(0xD9, 0xDB, 0xDE)
LEAD_FILL = RGBColor(0xE7, 0xF0, 0xEF)
OCHRE = RGBColor(0xB0, 0x7A, 0x1C)
OCHRE_TEXT = RGBColor(0x8A, 0x5D, 0x12)
WHITE = RGBColor(0xFF, 0xFF, 0xFF)
# Risk-matrix cells by severity (likelihood plus impact), as in the PDF deck.
SEVERITY = (RGBColor(0xF1, 0xF5, 0xF5), RGBColor(0xF1, 0xF5, 0xF5), RGBColor(0xDB, 0xEA, 0xE8),
            RGBColor(0xBF, 0xD9, 0xD5), RGBColor(0x9F, 0xC7, 0xC2))
LEVELS = ("Low", "Medium", "High")
# A Harvey ball by how full it is (0, 1/4, 1/2, 3/4, full); a dotted circle is "not yet known".
BALLS = ("○", "◔", "◑", "◕", "●")
UNKNOWN_BALL = "◌"
# The table style without fills or grid lines: rules are drawn per cell.
NO_GRID_STYLE = "{2D5ABB26-0587-4C30-8999-92F81FD0307C}"


def build_pptx_report(report: FinalConsultingReport, *, run_id: str | None = None,
                      prepared_on: date | None = None) -> bytes:
    """The deck as an editable .pptx, page for page the PDF deck's content."""
    deck = deck_context(report, run_id=run_id, prepared_on=prepared_on)
    pages = plan_pages(deck)
    presentation = Presentation()
    presentation.slide_width, presentation.slide_height = _e(SLIDE_W), _e(SLIDE_H)
    first_page = {}
    for number, page in enumerate(pages, start=1):
        page.number = number
        if page.slide is not None and not page.cont:
            first_page.setdefault(page.slide.key, number)
    for page in pages:
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])  # blank
        if page.kind == "cover":
            _draw_cover(slide, deck)
        elif page.kind == "summary":
            _draw_summary(slide, deck, page, first_page)
        elif page.kind == "divider":
            _draw_divider(slide, deck, first_page, page)
        else:
            _draw_body(slide, page)
    buffer = BytesIO()
    presentation.save(buffer)
    return buffer.getvalue()


# --- Planning: what goes on which page, at which step ------------------------------------


@dataclass
class Page:
    kind: str  # "cover" | "summary" | "body" | "divider"
    slide: Slide | None = None
    pieces: list[tuple[str, Block]] = field(default_factory=list)  # (role, block): "main" | "exhibit" | "below"
    step: tuple[float, float] = (1.0, 1.0)
    cont: bool = False
    number: int = 0

    @property
    def title(self) -> str:
        return (self.slide.title + ", cont.") if self.cont and self.slide is not None else (
            self.slide.title if self.slide is not None else "")


def plan_pages(deck: DeckContext) -> list[Page]:
    """Every page of the deck in order, each body page at its step, long ones
    continued over further pages."""
    pages = [Page("cover"), Page("summary", step=_summary_step(deck))]
    for slide in deck.slides:
        pages += _plan_slide(slide, fitted=True)
    if deck.appendix:
        pages.append(Page("divider"))
        for slide in deck.appendix:
            pages += _plan_slide(slide, fitted=False)
    return pages


def _width(slide: Slide) -> float:
    return MAIN_W if slide.has_side else FULL_W


def _pieces(slide: Slide) -> list[tuple[str, Block]]:
    pieces = [("main", block) for block in slide.main]
    if slide.exhibit is not None:
        pieces.append(("exhibit", slide.exhibit))
    return pieces + [("below", block) for block in slide.below]


def _plan_slide(slide: Slide, *, fitted: bool) -> list[Page]:
    pieces, width = _pieces(slide), _width(slide)
    steps = list(reversed(FITS)) if fitted else [(0.92, 0.8)]
    for step in steps:
        if sum(_height(role, block, width, step, slide) for role, block in pieces) <= BODY_H:
            return [Page("body", slide, pieces, step)]
    step = (1.0, 1.0) if fitted else steps[0]
    return [Page("body", slide, chunk, step, cont=i > 0)
            for i, chunk in enumerate(_paginate(pieces, width, step, slide))]


def _paginate(pieces: list[tuple[str, Block]], width: float, step, slide: Slide) -> list[list[tuple[str, Block]]]:
    """Pieces packed into pages, a table split by rows and a list by items where a page ends."""
    pages: list[list[tuple[str, Block]]] = [[]]
    used = 0.0
    queue = list(pieces)
    while queue:
        role, block = queue.pop(0)
        height = _height(role, block, width, step, slide)
        if used + height <= BODY_H or not pages[-1] and not _splittable(block):
            pages[-1].append((role, block))
            used += height
            continue
        head, tail = _split(role, block, width, step, slide, BODY_H - used)
        if head is not None:
            pages[-1].append((role, head))
        pages.append([])
        used = 0.0
        queue.insert(0, (role, tail if head is not None else block))
        if head is None and not _splittable(block):  # does not fit an empty page either: placed as it is
            pages[-1].append(queue.pop(0))
            used = BODY_H
    return [page for page in pages if page]


def _splittable(block: Block) -> bool:
    return (block.kind in ("table", "matrix") and len(block.rows) > 1) or (block.kind == "list" and len(block.items) > 1)


def _split(role: str, block: Block, width: float, step, slide: Slide, room: float) -> tuple[Block | None, Block]:
    """The largest head of a table's rows or a list's items that fits `room`, and the rest."""
    if not _splittable(block):
        return None, block
    count = len(block.rows) if block.kind in ("table", "matrix") else len(block.items)
    for n in range(count - 1, 0, -1):
        head, tail = _cut(block, n)
        if _height(role, head, width, step, slide) <= room:
            return head, tail
    return None, block


def _cut(block: Block, n: int) -> tuple[Block, Block]:
    if block.kind in ("table", "matrix"):
        lead = block.lead_row
        return (replace(block, rows=block.rows[:n], placements=block.placements[:n]),
                replace(block, rows=block.rows[n:], placements=block.placements[n:], title="", unit="",
                        lead_row=lead - n if lead is not None and lead >= n else None))
    return replace(block, items=block.items[:n]), replace(block, items=block.items[n:])


# --- Measuring ------------------------------------------------------------------------------


def _lines(text: str, width: float, size: float) -> int:
    """Lines a text takes in a box `width` inches wide at `size` points."""
    per_line = max(1, int(width * 72 / (size * CHAR_WIDTH)))
    total = 0
    for paragraph in str(text or "").split("\n"):
        words, line = paragraph.split(), 0
        current = 0
        for word in words:  # wrap by words, as PowerPoint does
            needed = len(word) if current == 0 else current + 1 + len(word)
            if needed > per_line and current:
                line += 1
                current = len(word)
            else:
                current = needed
            while current > per_line:  # a word longer than the line breaks
                line += 1
                current -= per_line
        total += line + 1
    return total


def _text_h(text: str, width: float, size: float) -> float:
    return _lines(text, width, size) * size * LINE / 72


def _points(value: float) -> float:
    return value / 72


def _mm(value: float) -> float:
    return value / 25.4


def _caption_h(block: Block, width: float, step, slide: Slide | None) -> float:
    t, s = step
    title = _caption_title(block, slide)
    height = 0.0
    if title or block.unit:
        height += _mm(1.8 * s) + _mm(3 * s)
        height += _text_h(title, width, 12 * t) if title else 0
        height += _text_h(block.unit, width, 9.5 * t) if block.unit else 0
    return height


def _caption_title(block: Block, slide: Slide | None) -> str:
    if slide is not None and block is slide.exhibit:
        return slide.caption_title
    if slide is not None and block.title.rstrip(".") == slide.title.rstrip("."):
        return ""
    return block.title


def _height(role: str, block: Block, width: float, step, slide: Slide | None = None) -> float:
    """How tall a block draws at a step (type scale, spacing scale), with the space after it."""
    t, s = step
    if role == "below":
        if block.kind == "callouts":
            cell = width / max(len(block.items), 1) - 0.25
            return max(_text_h(item, cell - 0.12, 11.5 * t) for item in block.items) + _mm(4 * s)
        return _text_block_h(block, width, 10.5 * t, s) + _mm(4 * s)
    if role == "main":
        first = slide is not None and slide.main and block is slide.main[0] and block.kind == "p"
        size = (15 if first else 14 if slide is not None and slide.key == "decisions" else 13) * t
        return _text_block_h(block, width, size, s) + (_mm(7 * s) if slide and slide.exhibit else _mm(3 * s))
    caption = _caption_h(block, width, step, slide)
    if block.kind == "chart":
        return caption + min(width * 0.42, 3.4)
    if block.kind == "table":
        return caption + _table_h(block, _column_widths(block, width), 12 * t, 10.5 * t, s)
    if block.kind == "matrix":
        drawing = 3 * _matrix_cell(t) + 0.55
        legend_w = width - MATRIX_AXIS - 3 * _matrix_cell(t) - 0.35
        legend = _table_h(block, _legend_widths(legend_w), 11.5 * t, 10.5 * t, s)
        return caption + max(drawing, legend)
    if block.kind in ("pillars", "track"):
        return caption + _columns_h(block, width, step)
    return _text_block_h(block, width, 13 * t, s)


def _text_block_h(block: Block, width: float, size: float, s: float) -> float:
    if block.kind == "subhead":
        return _text_h(block.text, width, 9) + _mm(6 * s)
    if block.kind == "p":
        return _text_h(block.text, width, size) + _mm(3 * s)
    if block.kind in ("list", "callouts"):
        return sum(_text_h(item, width - 0.3, size) + _mm(2 * s) for item in block.items) + _mm(1 * s)
    return 0.0


def _cell_text(cell: Cell) -> str:
    return (_ball(cell) + (" " + cell.text if cell.text else "")) if cell.mark is not None else cell.text


def _row_h(cells: list[Cell], widths: list[float], size: float, pad: float) -> float:
    lines = max((_lines(_cell_text(c), w - 0.18, size) for c, w in zip(cells, widths)), default=1)
    return lines * size * LINE / 72 + 2 * pad


def _table_h(block: Block, widths: list[float], size: float, head_size: float, s: float) -> float:
    pad = _mm((2.4 if block.numeric_columns else 3) * s)
    header = _row_h([Cell(h) for h in block.headers], widths, head_size, _mm(1.2 * s)) if any(block.headers) else 0
    return header + sum(_row_h(row, widths, size, pad) for row in block.rows) + _mm(3 * s)


def _column_widths(block: Block, width: float) -> list[float]:
    n = max([len(block.headers)] + [len(row) for row in block.rows] or [1])
    if block.mark_columns or block.numeric_columns:
        first = width * 0.30
        return [first] + [(width - first) / max(n - 1, 1)] * (n - 1)
    lengths = []
    for j in range(n):
        texts = [block.headers[j] if j < len(block.headers) else ""] + [_cell_text(r[j]) for r in block.rows if j < len(r)]
        lengths.append(min(max((len(t) for t in texts), default=4), 70) + 6)
    total = sum(lengths)
    return [width * length / total for length in lengths]


def _legend_widths(width: float) -> list[float]:
    return [0.36, (width - 0.36) * 0.38, (width - 0.36) * 0.62]


def _matrix_cell(t: float) -> float:
    return 0.78 * t


MATRIX_AXIS = 0.85  # room left of the grid for the rotated "Impact" and the level names


def _columns_h(block: Block, width: float, step) -> float:
    t, s = step
    n = max(len(block.items), 1)
    col = (width - 0.28 * (n - 1)) / n
    label, body = (13, 12) if block.kind == "pillars" else (12, 11)
    tallest = 0.0
    for head, text in zip(block.headers or [""] * n, block.items):
        height = _text_h(head, col, label * t) + _mm(2 * s) if head else 0
        tallest = max(tallest, height + _text_h(text, col, body * t))
    return _mm((3 if block.kind == "pillars" else 6) * s) + tallest + _mm(4 * s)


def _summary_parts(deck: DeckContext, step) -> float:
    t, s = step
    height = 0.0
    if deck.figures:
        height += 0.62 + _mm(5 + 2 * s) + _mm(4)
    width = MAIN_W - 0.6
    height += sum(_text_h(p.claim, width, 12 * t) + _mm(3.2 * s * 1.4) for p in deck.points)
    return height


def _summary_step(deck: DeckContext) -> tuple[float, float]:
    for step in reversed(FITS):
        if _summary_parts(deck, step) <= BODY_H:
            return step
    return FITS[0]


# --- Drawing --------------------------------------------------------------------------------


def _e(inches: float) -> Emu:
    """Whole EMUs: PowerPoint refuses a file with fractional coordinates."""
    return Emu(int(round(inches * 914400)))


def _box(slide, left: float, top: float, width: float, height: float, *, anchor=MSO_ANCHOR.TOP):
    shape = slide.shapes.add_textbox(_e(left), _e(top), _e(width), _e(max(height, 0.05)))
    frame = shape.text_frame
    frame.word_wrap = True
    frame.auto_size = MSO_AUTO_SIZE.NONE
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    frame.vertical_anchor = anchor
    return shape, frame


def _run(paragraph, text: str, size: float, colour: RGBColor, *, bold: bool = False, font: str = FONT,
         illustrative: bool = False):
    run = paragraph.add_run()
    run.text = text
    run.font.name, run.font.size, run.font.bold = font, Pt(size), bold
    run.font.color.rgb = colour
    if illustrative:
        run.font.underline = MSO_UNDERLINE.DASH_LINE
    return run


def _paragraph(frame, first: bool):
    return frame.paragraphs[0] if first else frame.add_paragraph()


def _spacing(paragraph, size: float, after_mm: float = 0.0) -> None:
    paragraph.line_spacing = Pt(size * LINE)
    paragraph.space_after = Pt(after_mm / 25.4 * 72)


def _bullet(paragraph, *, ordered: bool, indent: float = 0.3) -> None:
    properties = paragraph._p.get_or_add_pPr()
    properties.set("marL", str(_e(indent)))
    properties.set("indent", str(-_e(indent)))
    if ordered:
        etree.SubElement(properties, qn("a:buAutoNum")).set("type", "arabicPeriod")
    else:
        etree.SubElement(properties, qn("a:buChar")).set("char", "•")


def _rule(slide, left: float, top: float, width: float, colour: RGBColor, weight: float) -> None:
    line = slide.shapes.add_connector(1, _e(left), _e(top), _e(left + width), _e(top))
    line.line.color.rgb = colour
    line.line.width = Pt(weight)


def _rect(slide, left: float, top: float, width: float, height: float, fill: RGBColor, *, shape=MSO_SHAPE.RECTANGLE,
          border: RGBColor | None = None, border_pt: float = 0.75):
    item = slide.shapes.add_shape(shape, _e(left), _e(top), _e(width), _e(height))
    item.fill.solid()
    item.fill.fore_color.rgb = fill
    if border is None:
        item.line.fill.background()
    else:
        item.line.color.rgb = border
        item.line.width = Pt(border_pt)
    item.shadow.inherit = False
    return item


def _corners(slide, title: str, sticker: str, source: str, note: str, number: int) -> None:
    """The four corners of a page: the title, the sticker, the source and the page number."""
    long = len(title) > 150
    _, frame = _box(slide, MARGIN, 0.25, 10.55, BODY_TOP - 0.25 - 0.24, anchor=MSO_ANCHOR.BOTTOM)
    paragraph = frame.paragraphs[0]
    _spacing(paragraph, 16.5 if long else 20)
    _run(paragraph, title, 16.5 if long else 20, INK, bold=True)
    if sticker:
        width = 0.16 + len(sticker) * 0.075
        shape = _rect(slide, SLIDE_W - MARGIN - width, 0.39, width, 0.2, WHITE, border=OCHRE)
        frame = shape.text_frame
        frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
        frame.vertical_anchor = MSO_ANCHOR.MIDDLE
        paragraph = frame.paragraphs[0]
        paragraph.alignment = PP_ALIGN.CENTER
        _run(paragraph, sticker.upper(), 8, OCHRE_TEXT, bold=True)
    lines = [f"Source: {source}"] if source else []
    lines += [f"Note: {note}"] if note else []
    if lines:
        _, frame = _box(slide, MARGIN, BODY_BOTTOM + 0.16, 9.84, 0.4)
        for i, line in enumerate(lines):
            paragraph = _paragraph(frame, i == 0)
            _spacing(paragraph, 8, 0.8)
            _run(paragraph, line, 8, MUTED)
    _, frame = _box(slide, SLIDE_W - MARGIN - 1.6, BODY_BOTTOM + 0.16, 1.6, 0.2)
    paragraph = frame.paragraphs[0]
    paragraph.alignment = PP_ALIGN.RIGHT
    _run(paragraph, f"Confidential   {number}", 8, MUTED)


def _draw_cover(slide, deck: DeckContext) -> None:
    left, width = 0.95, 9.85
    _, frame = _box(slide, left, 0.85, width, 0.3)
    paragraph = frame.paragraphs[0]
    _run(paragraph, deck.status.upper(), 8, INK, bold=True)
    _run(paragraph, f"     Decision deck · {deck.date} · Confidential", 10, MUTED)
    _rule(slide, left, 2.1, 6.4, ACCENT, 2.5)
    title_h = _text_h(deck.title, width, 30) + 0.05
    _, frame = _box(slide, left, 2.32, width, title_h)
    paragraph = frame.paragraphs[0]
    _spacing(paragraph, 30)
    _run(paragraph, deck.title, 30, INK, bold=True)
    top = 2.32 + title_h + 0.2
    if deck.question != deck.title:
        height = _text_h(deck.question, 9.0, 13)
        _, frame = _box(slide, left, top, 9.0, height)
        paragraph = frame.paragraphs[0]
        _spacing(paragraph, 13)
        _run(paragraph, deck.question, 13, BODY)
        top += height + 0.3
    for i, (label, value) in enumerate(deck.brief[:6]):
        column, row = i % 3, i // 3
        _, frame = _box(slide, left + column * 2.99, top + row * 0.95, 2.75, 0.9)
        paragraph = frame.paragraphs[0]
        _run(paragraph, label, 8, MUTED)
        paragraph = frame.add_paragraph()
        _spacing(paragraph, 10)
        _run(paragraph, value, 10, INK)
    _rule(slide, left, 6.15, SLIDE_W - 2 * left, RULE, 0.5)
    _, frame = _box(slide, left, 6.22, SLIDE_W - 2 * left, 0.95)
    paragraph = frame.paragraphs[0]
    _run(paragraph, "Use of this document", 7.5, INK, bold=True)
    for line in deck.use_note:
        paragraph = frame.add_paragraph()
        _spacing(paragraph, 7.5, 0.8)
        _run(paragraph, line, 7.5, BODY)


def _draw_summary(slide, deck: DeckContext, page: Page, first_page: dict[str, int]) -> None:
    t, s = page.step
    _corners(slide, deck.summary_title, "", "", "", page.number)
    if deck.decisions:
        left = SLIDE_W - MARGIN - SIDE_W
        _rule(slide, left, BODY_TOP, SIDE_W, ACCENT, 2)
        _, frame = _box(slide, left, BODY_TOP + 0.12, SIDE_W, BODY_H - 0.12)
        paragraph = frame.paragraphs[0]
        _spacing(paragraph, 9, 2)
        _run(paragraph, "DECISIONS REQUESTED", 9, MUTED, bold=True)
        for decision in deck.decisions:
            paragraph = frame.add_paragraph()
            _spacing(paragraph, 11, 3)
            _bullet(paragraph, ordered=True, indent=0.25)
            _run(paragraph, decision, 11, INK)
    top = BODY_TOP
    if deck.figures:
        for i, figure in enumerate(deck.figures[:4]):
            _figure(slide, figure, MARGIN + i * 1.93, top, 1.8)
        top += 0.62 + _mm(4)
        _rule(slide, MARGIN, top, MAIN_W, RULE, 0.5)
        top += _mm(5 + 2 * s)
    if deck.points:
        _summary_points(slide, deck, first_page, top, t, s)


def _summary_points(slide, deck: DeckContext, first_page: dict[str, int], top: float, t: float, s: float) -> None:
    """The numbered claims as one borderless table, so the gap between two claims is the same however each wraps."""
    widths = [0.35, MAIN_W - 0.35 - 0.45, 0.45]
    gap = _mm(3.2 * s * 1.4)
    frame = slide.shapes.add_table(len(deck.points), 3, _e(MARGIN), _e(top), _e(MAIN_W),
                                   _e(len(deck.points) * (_points(12 * t * LINE) + gap)))
    _plain_table(frame)
    table = frame.table
    for j, width in enumerate(widths):
        table.columns[j].width = _e(width)
    for i, point in enumerate(deck.points):
        table.rows[i].height = _e(_points(12 * t * LINE) + gap)
        target = deck.point_targets[i] if i < len(deck.point_targets) else ""
        page = str(first_page[target]) if target in first_page else ""
        texts = ((str(i + 1), 12 * t, ACCENT, True), (point.claim, 12 * t, INK, True), (page, 9, MUTED, False))
        for j, (text, size, colour, bold) in enumerate(texts):
            cell = table.cell(i, j)
            cell.fill.background()
            _cell_frame(cell, 0, gap)
            cell.margin_left = cell.margin_right = 0
            paragraph = cell.text_frame.paragraphs[0]
            paragraph.alignment = PP_ALIGN.RIGHT if j == 2 else PP_ALIGN.LEFT
            _spacing(paragraph, size)
            if text:
                _run(paragraph, text, size, colour, bold=bold)


def _figure(slide, figure: Figure, left: float, top: float, width: float) -> float:
    height = _text_h(figure.value, width, 18) + _text_h(figure.label, width, 9) + 0.04
    _, frame = _box(slide, left, top, width, height)
    paragraph = frame.paragraphs[0]
    _spacing(paragraph, 18)
    _run(paragraph, figure.value, 18, ACCENT, bold=True, illustrative=figure.illustrative)
    paragraph = frame.add_paragraph()
    _spacing(paragraph, 9)
    _run(paragraph, figure.label, 9, MUTED)
    return height


def _draw_divider(slide, deck: DeckContext, first_page: dict[str, int], page: Page) -> None:
    _rule(slide, MARGIN, 0.9, 4.72, ACCENT, 2.5)
    _, frame = _box(slide, MARGIN, 1.05, 6, 0.6)
    _run(frame.paragraphs[0], "Appendix", 30, INK, bold=True)
    half = (len(deck.appendix) + 1) // 2
    for column, slides in enumerate((deck.appendix[:half], deck.appendix[half:])):
        _, frame = _box(slide, MARGIN + column * 6.2, 2.0, 5.7, 4.6)
        for i, item in enumerate(slides):
            paragraph = _paragraph(frame, i == 0)
            _spacing(paragraph, 11, 2.5)
            _run(paragraph, item.title, 11, INK)
            if item.key in first_page:
                _run(paragraph, f"   {first_page[item.key]}", 11, MUTED)
    _, frame = _box(slide, SLIDE_W - MARGIN - 1.6, BODY_BOTTOM + 0.16, 1.6, 0.2)
    frame.paragraphs[0].alignment = PP_ALIGN.RIGHT
    _run(frame.paragraphs[0], f"Confidential   {page.number}", 8, MUTED)


def _draw_body(slide, page: Page) -> None:
    item = page.slide
    _corners(slide, page.title, item.sticker, item.source, item.note, page.number)
    width = _width(item)
    if item.has_side and not page.cont:
        _draw_side(slide, item)
    top = BODY_TOP
    for index, (role, block) in enumerate(page.pieces):
        height = _height(role, block, width, page.step, item)
        if block.kind == "chart":  # a chart takes the room the page has left
            rest = sum(_height(r, b, width, page.step, item) for r, b in page.pieces[index + 1:])
            height = max(height, BODY_BOTTOM - top - rest)
        _draw_piece(slide, role, block, MARGIN, top, width, height, page.step, item)
        top += height


def _draw_side(slide, item: Slide) -> None:
    left = SLIDE_W - MARGIN - SIDE_W
    _rule(slide, left, BODY_TOP, SIDE_W, ACCENT, 2)
    top = BODY_TOP + _mm(3)
    for figure in item.figures:
        top += _figure(slide, figure, left, top, SIDE_W) + _mm(5)
    for block in item.side:
        if block.kind == "callouts":
            for text in block.items:
                height = _text_h(text, SIDE_W - 0.14, 11)
                _callout(slide, text, left, top, SIDE_W, height, 11)
                top += height + _mm(3)
        else:
            height = _text_block_h(block, SIDE_W, 11, 1)
            _text_block(slide, block, left, top, SIDE_W, height, 11, 1, BODY)
            top += height


def _callout(slide, text: str, left: float, top: float, width: float, height: float, size: float) -> None:
    _rect(slide, left, top + 0.02, 0.028, height - 0.02, ACCENT)
    _, frame = _box(slide, left + 0.12, top, width - 0.12, height)
    paragraph = frame.paragraphs[0]
    _spacing(paragraph, size)
    _run(paragraph, text, size, INK, bold=True)


def _text_block(slide, block: Block, left: float, top: float, width: float, height: float, size: float, s: float,
                colour: RGBColor, *, lead: bool = False) -> None:
    _, frame = _box(slide, left, top, width, height)
    if block.kind == "subhead":
        paragraph = frame.paragraphs[0]
        _spacing(paragraph, 9, 2 * s)
        _run(paragraph, block.text.upper(), 9, MUTED, bold=True)
    elif block.kind == "p":
        paragraph = frame.paragraphs[0]
        _spacing(paragraph, size, 3 * s)
        _run(paragraph, block.text, size, INK if lead else colour)
    else:
        for i, text in enumerate(block.items):
            paragraph = _paragraph(frame, i == 0)
            _spacing(paragraph, size, 2 * s)
            _bullet(paragraph, ordered=block.ordered)
            _run(paragraph, text, size, colour)


def _draw_piece(slide, role: str, block: Block, left: float, top: float, width: float, height: float, step,
                item: Slide) -> None:
    t, s = step
    if role == "below":
        if block.kind == "callouts":
            cell = width / max(len(block.items), 1)
            for i, text in enumerate(block.items):
                _callout(slide, text, left + i * cell, top, cell - 0.25, height - _mm(4 * s), 11.5 * t)
        else:
            _text_block(slide, block, left, top, width, height, 10.5 * t, s, BODY)
        return
    if role == "main":
        first = bool(item.main) and block is item.main[0] and block.kind == "p"
        size = (15 if first else 14 if item.key == "decisions" else 13) * t
        _text_block(slide, block, left, top, width, height, size, s, BODY, lead=first)
        return
    # The exhibit: a rule, its caption, then the drawing.
    title = _caption_title(block, item)
    caption = _caption_h(block, width, step, item)
    if caption:
        if block.kind not in ("track",):
            _rule(slide, left, top, width, INK, 1.2)
        _, frame = _box(slide, left, top + _mm(1.8 * s), width, caption)
        first = True
        if title:
            paragraph = frame.paragraphs[0]
            _spacing(paragraph, 12 * t)
            _run(paragraph, title, 12 * t, INK, bold=True)
            first = False
        if block.unit:
            paragraph = _paragraph(frame, first)
            _spacing(paragraph, 9.5 * t)
            _run(paragraph, block.unit, 9.5 * t, MUTED)
    body_top = top + caption
    body_h = height - caption
    if block.kind == "table":
        _table(slide, block, left, body_top, _column_widths(block, width), 12 * t, 10.5 * t, s)
    elif block.kind == "chart":
        _chart(slide, block, left, body_top, width, body_h)
    elif block.kind == "matrix":
        _matrix(slide, block, left, body_top, width, step)
    elif block.kind in ("pillars", "track"):
        _columns(slide, block, left, body_top, width, step)


def _ball(cell: Cell) -> str:
    if cell.fill is None:
        return UNKNOWN_BALL
    return BALLS[max(0, min(4, round(cell.fill * 4)))]


def _plain_table(frame) -> None:
    properties = frame.table._tbl.tblPr
    properties.set("firstRow", "0")
    properties.set("bandRow", "0")
    style = properties.find(qn("a:tableStyleId"))
    if style is None:
        style = etree.SubElement(properties, qn("a:tableStyleId"))
    style.text = NO_GRID_STYLE


def _border(cell, colour: RGBColor, weight: float, side: str = "a:lnB") -> None:
    properties = cell._tc.get_or_add_tcPr()
    line = etree.Element(qn(side), w=str(int(weight * 12700)), cap="flat", cmpd="sng", algn="ctr")
    fill = etree.SubElement(line, qn("a:solidFill"))
    etree.SubElement(fill, qn("a:srgbClr")).set("val", str(colour))
    properties.insert(0, line)  # borders come before a cell's fill


def _table(slide, block: Block, left: float, top: float, widths: list[float], size: float, head_size: float,
           s: float) -> None:
    headers = any(block.headers)
    rows = len(block.rows) + (1 if headers else 0)
    columns = len(widths)
    pad = _mm((2.4 if block.numeric_columns else 3) * s)
    # Each row's height is a minimum: PowerPoint grows a row to its text, so every row keeps the same
    # padding whatever the estimate. The estimate (`_table_h`) only places what comes after the table.
    heights = ([_points(head_size * LINE) + _mm(1.2 * s)] if headers else [])
    heights += [_points(size * LINE) + 2 * pad] * len(block.rows)
    frame = slide.shapes.add_table(rows, columns, _e(left), _e(top), _e(sum(widths)), _e(sum(heights)))
    _plain_table(frame)
    table = frame.table
    for j, width in enumerate(widths):
        table.columns[j].width = _e(width)
    for i, height in enumerate(heights):
        table.rows[i].height = _e(height)
    offset = 1 if headers else 0
    if headers:
        for j in range(columns):
            cell = table.cell(0, j)
            _cell_frame(cell, 0, _mm(1.2 * s))
            cell.vertical_anchor = MSO_ANCHOR.BOTTOM
            paragraph = cell.text_frame.paragraphs[0]
            paragraph.alignment = _alignment(block, j, header=True)
            _run(paragraph, block.headers[j] if j < len(block.headers) else "", head_size, MUTED, bold=True)
            _border(cell, INK, 0.75)
    for i, row in enumerate(block.rows):
        lead = block.lead_row == i
        for j in range(columns):
            cell = table.cell(i + offset, j)
            _cell_frame(cell, pad, pad)
            if lead:
                cell.fill.solid()
                cell.fill.fore_color.rgb = LEAD_FILL
            else:
                cell.fill.background()
            _border(cell, RULE, 0.5)
            if j >= len(row):
                continue
            item = row[j]
            paragraph = cell.text_frame.paragraphs[0]
            paragraph.alignment = _alignment(block, j)
            _spacing(paragraph, size)
            if item.mark is not None:
                _run(paragraph, _ball(item), size * 1.15, ACCENT if item.fill is not None else MUTED, font=MARK_FONT)
                if item.text:
                    _run(paragraph, " " + item.text, size, INK, bold=lead)
            else:
                _run(paragraph, item.text, size, INK, bold=lead, illustrative=item.illustrative)


def _cell_frame(cell, top: float, bottom: float) -> None:
    cell.margin_left = _e(0.06)
    cell.margin_right = _e(0.12)
    cell.margin_top, cell.margin_bottom = _e(top), _e(bottom)
    cell.text_frame.word_wrap = True


def _alignment(block: Block, column: int, *, header: bool = False):
    if column in block.mark_columns:
        return PP_ALIGN.CENTER
    if column in block.numeric_columns:
        return PP_ALIGN.RIGHT
    return PP_ALIGN.LEFT


def _chart(slide, block: Block, left: float, top: float, width: float, height: float) -> None:
    """A native chart from the engine's numbers; without them, the exhibit's caption stands alone."""
    if not block.series or not block.categories:
        return
    data = CategoryChartData()
    data.categories = block.categories
    for name, values in block.series:
        data.add_series(name, [round(v, 2) if v is not None else None for v in values], number_format="#,##0")
    kind = XL_CHART_TYPE.LINE if block.chart == "line" else XL_CHART_TYPE.BAR_CLUSTERED
    chart = slide.shapes.add_chart(kind, _e(left), _e(top + 0.05), _e(width), _e(max(height - 0.1, 1.0)), data).chart
    chart.font.name, chart.font.size = FONT, Pt(10)
    chart.font.color.rgb = MUTED
    chart.has_legend = True
    chart.legend.position = XL_LEGEND_POSITION.BOTTOM
    chart.legend.include_in_layout = False
    value_axis = chart.value_axis
    value_axis.has_major_gridlines = True
    value_axis.major_gridlines.format.line.color.rgb = RULE
    value_axis.format.line.fill.background()
    value_axis.tick_labels.number_format = "#,##0"
    value_axis.tick_labels.number_format_is_linked = False
    category_axis = chart.category_axis
    category_axis.tick_label_position = XL_TICK_LABEL_POSITION.LOW
    category_axis.format.line.color.rgb = INK
    styles = {"Base": (ACCENT, 2.4, None), "Low": (MUTED, 1.4, MSO_LINE_DASH_STYLE.DASH), "High": (ACCENT_SOFT, 1.6, None)}
    for i, series in enumerate(chart.plots[0].series):
        if block.chart == "line":
            colour, weight, dash = styles.get(series.name, (MUTED, 1.4, None))
            series.smooth = False
            series.format.line.color.rgb = colour
            series.format.line.width = Pt(weight)
            if dash is not None:
                series.format.line.dash_style = dash
            series.marker.style = None
            series.marker.format.fill.background()
            series.marker.format.line.fill.background()
        else:
            series.format.fill.solid()
            series.format.fill.fore_color.rgb = ACCENT if i == 0 else ACCENT_SOFT
    if block.chart == "line":
        from pptx.enum.chart import XL_MARKER_STYLE

        for series in chart.plots[0].series:
            series.marker.style = XL_MARKER_STYLE.NONE


def _matrix(slide, block: Block, left: float, top: float, width: float, step) -> None:
    """Likelihood by impact, each risk a numbered dot, drawn from the ratings; the risks and controls beside it."""
    t, s = step
    cell = _matrix_cell(t)
    x0, y0 = left + MATRIX_AXIS, top + 0.05
    for li in range(3):
        for ii in range(3):
            _rect(slide, x0 + li * cell, y0 + (2 - ii) * cell, cell, cell, SEVERITY[li + ii], border=WHITE, border_pt=2)
    for i, name in enumerate(LEVELS):
        _, frame = _box(slide, x0 + i * cell, y0 + 3 * cell + 0.04, cell, 0.2)
        frame.paragraphs[0].alignment = PP_ALIGN.CENTER
        _run(frame.paragraphs[0], name, 9.5 * t, MUTED)
        _, frame = _box(slide, x0 - 0.62, y0 + (2 - i) * cell + cell / 2 - 0.1, 0.55, 0.2)
        frame.paragraphs[0].alignment = PP_ALIGN.RIGHT
        _run(frame.paragraphs[0], name, 9.5 * t, MUTED)
    _, frame = _box(slide, x0, y0 + 3 * cell + 0.25, 3 * cell, 0.22)
    frame.paragraphs[0].alignment = PP_ALIGN.CENTER
    _run(frame.paragraphs[0], "Likelihood", 10 * t, INK, bold=True)
    # A rotated box turns about its centre: place it unrotated so that centre sits left of the level names.
    label, frame = _box(slide, left + 0.11 - 1.5 * cell, y0 + 1.5 * cell - 0.11, 3 * cell, 0.22)
    label.rotation = 270
    frame.paragraphs[0].alignment = PP_ALIGN.CENTER
    _run(frame.paragraphs[0], "Impact", 10 * t, INK, bold=True)
    # Each dot carries its row's number, so a continued matrix keeps the numbers of its legend.
    placed: dict[tuple[int, int], list[str]] = {}
    for row, where in zip(block.rows, block.placements):
        placed.setdefault(where, []).append(row[0].text if row else "")
    for (li, ii), numbers in placed.items():
        # As many dots a line as the cell holds with a margin; more lines, and smaller dots, when it is crowded.
        dot, room = 0.25 * t, cell - 0.1
        per_line = max(1, int((room + 0.04) // (dot + 0.04)))
        lines = [numbers[i:i + per_line] for i in range(0, len(numbers), per_line)]
        dot = min(dot, (room + 0.04) / len(lines) - 0.04)
        for r, line in enumerate(lines):
            cy = y0 + (2 - ii) * cell + cell / 2 + (r - (len(lines) - 1) / 2) * (dot + 0.04)
            for c, n in enumerate(line):
                cx = x0 + li * cell + cell / 2 + (c - (len(line) - 1) / 2) * (dot + 0.04)
                circle = _rect(slide, cx - dot / 2, cy - dot / 2, dot, dot, ACCENT, shape=MSO_SHAPE.OVAL)
                frame = circle.text_frame
                frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
                frame.vertical_anchor = MSO_ANCHOR.MIDDLE
                frame.paragraphs[0].alignment = PP_ALIGN.CENTER
                _run(frame.paragraphs[0], n, 38 * dot, WHITE, bold=True)  # 9.5 pt in a 0.25-inch dot
    legend_left = x0 + 3 * cell + 0.35
    legend = replace(block, mark_columns=set(), numeric_columns=set())
    _table(slide, legend, legend_left, top, _legend_widths(left + width - legend_left), 11.5 * t, 10.5 * t, s)
    # The risk names in bold and the numbers in the accent, as in the PDF deck's legend.
    frame = slide.shapes[-1].table
    for i in range(1, len(frame.rows)):
        for run in frame.cell(i, 0).text_frame.paragraphs[0].runs:
            run.font.color.rgb, run.font.bold = ACCENT, True
        for run in frame.cell(i, 1).text_frame.paragraphs[0].runs:
            run.font.bold = True


def _columns(slide, block: Block, left: float, top: float, width: float, step) -> None:
    t, s = step
    n = max(len(block.items), 1)
    col = (width - 0.28 * (n - 1)) / n
    pillars = block.kind == "pillars"
    label_size, body_size = (13 * t, 12 * t) if pillars else (12 * t, 11 * t)
    if not pillars:
        _rule(slide, left, top, width, INK, 1.2)
    for i, (head, text) in enumerate(zip(block.headers or [""] * n, block.items)):
        x = left + i * (col + 0.28)
        if pillars:
            _rule(slide, x, top, col, ACCENT, 2)
        else:
            _rect(slide, x, top - 0.07, 0.14, 0.14, ACCENT, shape=MSO_SHAPE.OVAL)
        y = top + _mm((3 if pillars else 6) * s)
        height = (_text_h(head, col, label_size) if head else 0) + _mm(2 * s) + _text_h(text, col, body_size)
        _, frame = _box(slide, x, y, col, height)
        first = True
        if head:
            paragraph = frame.paragraphs[0]
            _spacing(paragraph, label_size, 2 * s)
            _run(paragraph, head, label_size, ACCENT, bold=True)
            first = False
        paragraph = _paragraph(frame, first)
        _spacing(paragraph, body_size)
        _run(paragraph, text, body_size, BODY)
