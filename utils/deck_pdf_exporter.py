"""The deck as a PDF: the main client document, a 16:9 reading deck.

The deck and the decision memo make one argument from one storyline. Both
are built from `utils.pdf_exporter.report_context`: each body slide is one of
the memo's body sections, titled with the same action title, so a test can
hold the two documents to the same claims in the same order.

The deck is the memo's visual cut, not its shorter twin. A body
page carries its action title and one exhibit; the reasoning in sentences
stays in the memo, and the memo's so-what line is not repeated here. Where
the memo argues in prose, the deck draws the same content from the run's
structured fields:
- evidence: the hypotheses the analysis has settled, each with a status mark,
  and the count per status beside them (or the uploaded data's first result,
  or the root-cause drivers ranked by likelihood);
- options: criterion scores as Harvey balls, the leading option highlighted;
- recommendation: the recommendation, then what it should achieve as pillars;
- risks: a likelihood-by-impact matrix, numbered, beside each risk's control;
- next steps: the first actions, with owner, timing and when each is done;
- decisions: the asks, then the decision gates on a track.
The risk ratings and the callouts on the evidence and risks pages come from
the storyline (`exhibits.risks`, `key_bullets`). A storyline written before
them, or ratings that do not match the memo's risks one for one, gets the
memo's risks and controls as a table and no callouts. Labels for the
recommendation and a gate roadmap were tried and removed: they lost the
owners, thresholds and reasons an evaluation valued.

Each page follows the grammar a reader of strategy-firm decks expects:
- the action title top left, carrying the claim; a sticker ("Illustrative",
  "Preliminary") top right; the source bottom left; the page number bottom
  right;
- one exhibit per page. An exhibit the page has no room for moves to the
  appendix; nothing is cut;
- text a page cannot hold flows onto a continuation page whose title ends
  ", cont.". The title is a running element, so the renderer repeats it.

A page fills its slide (`fit_slides`): the PDF is laid out once with each
body page and the summary at every step of `FITS`, and each takes the
largest step that keeps it on one page. A page that does not fit even at the
smallest step keeps the design size and continues, as before.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from datetime import date

from markupsafe import Markup

from core.schemas import DeckExhibits, FinalConsultingReport, RiskRating
from utils.pdf_exporter import (_ACCENT, _CHART_FONT, _INK, _MUTED, ASSETS_DIR, HYPOTHESIS_STATUS, Block, Cell, Figure,
                                Point, Section, _environment, _text, _texts, cash_curve_svg, render_document,
                                report_context)

# Which storyline entry each memo section is drawn from.
STORYLINE_IDS = {
    "evidence": "evidence_status",
    "economics": "financials",
    "options": "options",
    "recommendation": "recommendation",
    "risks": "risks",
    "next_steps": "roadmap",
}
# A title longer than this is set smaller, so three lines still fit the title band.
LONG_TITLE_CHARS = 150
# The side column does not continue onto a second page: it holds about 24 lines
# of 11 pt text (84 mm by 140 mm), about 44 characters a line. A block that
# would not fit moves under the exhibit, where the page can continue.
SIDE_LINES = 24
SIDE_CHARS_PER_LINE = 44
# Exhibits drawn rather than tabled: the recommendation's pillars, the gate track, the risk matrix.
DIAGRAMS = ("pillars", "track", "matrix")
# Pages that print the storyline's callouts beside their exhibit, at most three. Not the
# options page: its title names the leader, and the table and its warnings fill the page.
# Not the economics page: its key figures, computed by the engine, are its callouts, and
# a model-written number beside them restated or contradicted them in the first runs.
CALLOUT_PAGES = ("evidence", "risks")
CALLOUTS = 3
# The evidence page lists at most this many hypotheses or drivers; the appendix has them all.
EVIDENCE_ROWS = 5
# A label before a colon ("Gate 1 (day 30): ...", "Financial: ...") heads its column when it is this short.
LABEL_WORDS = 6
# Public strategy-firm reading decks, measured over 181 body pages:
# the median page carries about 119 words and about 63% of body pages are
# charts, diagrams or tables of figures. Measured on every run, never enforced
# by cutting.
MBB_MEDIAN_WORDS = 119
VISUAL_SHARE = 0.6

# How full a Harvey ball is drawn. None is an open dashed circle: not yet known.
_STATUS_FILL = {"supported": 1.0, "partially_supported": 0.5, "not_supported": 0.0, "inconclusive": None}
_LIKELIHOOD_FILL = {"high": 1.0, "medium": 0.5, "low": 0.25}
# The evidence page's key figures: how many hypotheses stand where.
_STATUS_FIGURE = {"supported": "Supported by the evidence", "partially_supported": "Partly supported",
                  "not_supported": "Not supported by the evidence", "inconclusive": "Not yet tested"}
# Risk-matrix levels, low to high, and the tint of a cell by how severe it is (likelihood plus impact).
_LEVELS = ("low", "medium", "high")
_SEVERITY_TINT = ("#f1f5f5", "#f1f5f5", "#dbeae8", "#bfd9d5", "#9fc7c2")
# How a page fills its slide: each step scales the main column's type and its
# spacing (deck.css, --type and --space), smallest first. 1.0 is the design
# size; the steps below it keep a slightly long page off a continuation page.
# Type stops at 1.2, so the lead paragraph (18 pt) stays under the title (20
# pt); past that, only the spacing grows.
FITS = ((0.85, 0.5), (0.92, 0.7), (1.0, 1.0), (1.05, 1.35), (1.1, 1.7), (1.15, 2.1), (1.2, 2.5), (1.2, 3.2),
        (1.2, 4.0))
# The deck's cash curve, in drawing units 640 wide: taller than the memo's, to fill the page under its caption.
CHART_HEIGHT = 360


@dataclass
class Slide:
    key: str
    title: str
    sticker: str = ""
    exhibit: Block | None = None
    main: list[Block] = field(default_factory=list)  # text in the main column (above the exhibit, or instead of one)
    side: list[Block] = field(default_factory=list)  # the column beside the exhibit
    below: list[Block] = field(default_factory=list)  # notes under the exhibit, where the page can continue
    figures: list[Figure] = field(default_factory=list)
    source: str = ""
    note: str = ""
    appendix: bool = False
    wide: bool = False  # the exhibit takes the full width
    fit: tuple[float, float] | None = None  # scale of type and spacing (FITS); None is the design size
    anchor: str = ""  # the page's id, when not its key (a measurement render sets each step apart)

    @property
    def long_title(self) -> bool:
        return len(self.title) > LONG_TITLE_CHARS

    @property
    def has_side(self) -> bool:
        return not self.wide and bool(self.side or self.figures)

    @property
    def caption_title(self) -> str:
        """The exhibit's own title, unless the page title already says it."""
        if self.exhibit is None or self.exhibit.title.rstrip(".") == self.title.rstrip("."):
            return ""
        return self.exhibit.title

    @property
    def visual(self) -> bool:
        """What a reader looks at rather than reads: a chart, a diagram, a table
        of figures or marks, or key figures."""
        block = self.exhibit
        if block is None:
            return bool(self.figures)
        return (block.kind == "chart" or block.kind in DIAGRAMS or bool(block.numeric_columns)
                or any(cell.mark for row in block.rows for cell in row))


@dataclass
class DeckContext:
    title: str
    question: str
    date: str
    created: str
    lang: str
    status: str
    brief: list[tuple[str, str]]
    use_note: list[str]
    ai_statement: str
    summary_title: str
    points: list[Point]  # the summary prints each claim; its so-what stays in the memo
    point_targets: list[str]  # the slide each summary point is argued on
    figures: list[Figure]
    decisions: list[str]
    slides: list[Slide]
    appendix: list[Slide]
    summary_fit: tuple[float, float] | None = None


def deck_context(report: FinalConsultingReport, *, run_id: str | None = None,
                 prepared_on: date | None = None) -> DeckContext:
    """Everything the deck prints, as plain data, from the same context as the memo."""
    memo = report_context(report, run_id=run_id, prepared_on=prepared_on)
    storyline = {slide.slide_id: slide for slide in report.deck_outline.slides} if report.deck_outline else {}

    slides: list[Slide] = []
    moved: list[Slide] = []  # exhibits a body page has no room for
    for section in memo.sections:
        slide, extra = _body_slide(section, storyline.get(STORYLINE_IDS.get(section.key, "")), memo.figures, report)
        slides.append(slide)
        moved += extra
    closing = _decisions_slide(memo.decisions, storyline.get("takeaways"))
    if closing is not None:
        # The decision gates close the deck under the decisions they follow
        # from, unless the next-steps page already draws them.
        steps = next((s for s in slides if s.key == "next_steps"), None)
        gates = next((_after(_text_blocks(s), "Decision gates") for s in memo.sections if s.key == "next_steps"), None)
        if gates is not None and steps is not None and (steps.exhibit is None or steps.exhibit.kind != "track"):
            closing.exhibit = _columns("track", gates)
            closing.exhibit.title = "Decision gates"
        slides.append(closing)

    appendix = moved + [page for section in memo.appendices for page in _appendix_slides(section)]
    for page in appendix:
        page.appendix = True

    titles = {s.key: s.title for s in slides}
    targets = [next((key for key, title in titles.items() if title == p.claim), "") for p in memo.points]
    return DeckContext(
        title=memo.title, question=memo.question, date=memo.date, created=memo.created, lang=memo.lang,
        status=memo.status, brief=memo.brief, use_note=memo.use_note, ai_statement=memo.ai_statement,
        summary_title=memo.lead or memo.title, points=memo.points, point_targets=targets,
        figures=memo.figures, decisions=memo.decisions, slides=slides, appendix=appendix,
    )


def _exhibits(section: Section) -> list[Block]:
    return [b for b in section.blocks if b.kind in ("table", "chart")]


def _text_blocks(section: Section) -> list[Block]:
    return [b for b in section.blocks if b.kind in ("p", "list", "subhead")]


def _body_slide(section: Section, entry, figures: list[Figure],
                report: FinalConsultingReport) -> tuple[Slide, list[Slide]]:
    """One body page per memo section: its heading and one exhibit."""
    exhibits = _exhibits(section)
    if section.key == "economics":  # the cash curve shows the case; the scenario table goes to the appendix
        exhibits.sort(key=lambda b: b.kind != "chart")
    exhibit = exhibits[0] if exhibits else None
    to_appendix = exhibits[1:]
    text = _text_blocks(section)
    slide = Slide(section.key, section.heading)
    labels = _labels(report)

    if section.key == "evidence" and exhibit is None:
        exhibit, slide.figures = _evidence_exhibit(report)
    elif section.key == "economics":
        slide.figures = figures
        if exhibit is not None and exhibit.kind == "chart" and report.financial_model is not None:
            model = report.financial_model
            taller = cash_curve_svg([("Low", model.low), ("Base", model.base), ("High", model.high)],
                                    model.base.currency, height=CHART_HEIGHT)
            exhibit = replace(exhibit, svg=taller or exhibit.svg)
    elif section.key == "options" and exhibit is not None:
        # The title names the decisive trade-off; the scores show the rest.
        exhibit = _harvey_table(exhibit)
        slide.below = [b for b in text if b.kind == "list"][:1]  # the evaluation's warnings, if any
    elif section.key == "recommendation":
        slide.main = [b for b in text[:1] if b.kind == "p"]
        # What it should achieve; the reasons are the pages before this one.
        outcomes = _after(text, "What it should achieve") or _after(text, "Why")
        exhibit = _columns("pillars", outcomes) if outcomes is not None else None
    elif section.key == "risks" and exhibit is not None:
        # The page shows each risk and its control; why each matters is argued
        # in the memo, which keeps the three columns.
        ratings = labels.risks if labels else []
        memo_risks = report.executive_memo.risks_and_mitigations if report.executive_memo else []
        if ratings and len(ratings) == len(memo_risks):
            exhibit = _risk_matrix(ratings, exhibit)
        elif exhibit.headers[:3] == ["Risk", "Why it matters", "Control"]:
            exhibit = replace(exhibit, headers=["Risk", "Control"],
                              rows=[[row[0], row[2]] for row in exhibit.rows if len(row) >= 3])
    elif section.key == "next_steps" and exhibit is None:
        # No first actions: the gates are the page. Otherwise the page shows
        # the actions its title names, and the gates close the deck.
        gates = _after(text, "Decision gates")
        exhibit = _columns("track", gates) if gates is not None else None

    if exhibit is None and not slide.main:
        slide.main = text
    slide.exhibit = exhibit
    if exhibit is not None:
        slide.sticker, slide.note = exhibit.sticker, exhibit.note
    slide.source = (exhibit.source if exhibit is not None and exhibit.source
                    else _text(entry.source_note) if entry is not None else "")
    callouts = _texts(entry.key_bullets)[:CALLOUTS] if labels and entry is not None and section.key in CALLOUT_PAGES else []
    if callouts:  # beside the key figures when the page has them, else under the exhibit
        block = Block("callouts", items=callouts)
        if slide.figures:
            slide.side.append(block)
        else:
            slide.below.insert(0, block)
    _fit_side(slide)

    moved = [Slide(f"{section.key}-{i}", b.title, exhibit=b, sticker=b.sticker, source=b.source, note=b.note)
             for i, b in enumerate(to_appendix, start=2)]
    return slide, moved


def _evidence_exhibit(report: FinalConsultingReport) -> tuple[Block | None, list[Figure]]:
    """What the evidence page shows when the memo's evidence is prose: the
    root-cause drivers by likelihood, or the hypotheses the analysis settled."""
    cause = report.root_cause
    if cause is not None and cause.driver_tree:
        order = list(_LIKELIHOOD_FILL)
        drivers = sorted(cause.driver_tree, key=lambda d: order.index(d.likelihood))[:EVIDENCE_ROWS]
        rows = [[Cell(_text(d.driver)), Cell(d.likelihood.capitalize(), mark=harvey_ball(_LIKELIHOOD_FILL[d.likelihood]),
                     fill=_LIKELIHOOD_FILL[d.likelihood])]
                for d in drivers]
        more = len(cause.driver_tree) - len(drivers)
        return Block("table", title="Likely drivers, most likely first", headers=["Driver", "Likelihood"], rows=rows,
                     unit="Likelihood is a judgement from the analysis, not a measurement",
                     sticker="Preliminary", source="Root-cause analysis of the brief.",
                     note=f"{more} less likely driver{'s are' if more > 1 else ' is'} in the memo." if more else ""), []

    synthesis = report.insight_synthesis
    statuses = synthesis.hypothesis_support_status if synthesis is not None else []
    if not statuses:
        return None, []
    order = list(_STATUS_FILL)
    settled = sorted((s for s in statuses if s.status != "inconclusive"), key=lambda s: order.index(s.status))
    listed = (settled or list(statuses))[:EVIDENCE_ROWS]
    rows = [[Cell(_text(s.hypothesis)),
             Cell(HYPOTHESIS_STATUS.get(s.status, s.status), mark=harvey_ball(_STATUS_FILL.get(s.status)),
                  fill=_STATUS_FILL.get(s.status))]
            for s in listed]
    counts = [(label, sum(1 for s in statuses if s.status == key)) for key, label in _STATUS_FIGURE.items()]
    figures = [Figure(label, str(n), False) for label, n in counts if n]
    untested = any(s.status == "inconclusive" for s in statuses)
    return Block(
        "table", title="Hypotheses the analysis has settled" if settled else "Hypotheses still to test",
        unit=f"{len(settled)} of {len(statuses)} hypotheses settled by the analysis so far",
        headers=["Hypothesis", "Evidence so far"], rows=rows, sticker="Preliminary" if untested else "",
        source="Analysis of the brief" + (" and the uploaded data" if report.data_profile else "") + ".",
        note=f"All {len(statuses)} hypotheses, with the evidence on each, are in the appendix.",
    ), figures


def _harvey_table(table: Block) -> Block:
    """The options table with each 1-5 criterion score drawn as a Harvey ball
    (empty is 1, full is 5). The weighted total, computed in code, stays a
    number, and the leading option's row is highlighted."""
    last = len(table.headers) - 1
    rows = []
    for row in table.rows:
        cells = list(row)
        for i in range(1, min(last, len(cells))):
            score = cells[i].text
            if score.isdigit() and 1 <= int(score) <= 5:
                cells[i] = Cell("", mark=harvey_ball((int(score) - 1) / 4), alt=f"{score} of 5", fill=(int(score) - 1) / 4)
        rows.append(cells)
    return replace(table, rows=rows, lead_row=0, mark_columns=set(range(1, last)),
                   unit="Each criterion scored from 1 (empty ball) to 5 (full ball); criterion weight in brackets")


def _labels(report: FinalConsultingReport) -> DeckExhibits | None:
    """The storyline's exhibit labels, or None for a storyline written before
    them: its 20-word bullets are not callouts, so they stay out of the deck."""
    exhibits = report.deck_outline.exhibits if report.deck_outline is not None else None
    return exhibits if exhibits is not None and exhibits.risks else None


def _risk_matrix(ratings: list[RiskRating], table: Block) -> Block:
    """The memo's risks, numbered in its order, placed by likelihood and
    impact, with each risk's control beside the matrix."""
    rows = [[Cell(str(n)), Cell(_text(r.risk)), Cell(_text(r.control))] for n, r in enumerate(ratings, start=1)]
    return Block("matrix", title=table.title, headers=["", "Risk", "Control"], rows=rows, svg=risk_matrix_svg(ratings),
                 placements=[(_LEVELS.index(r.likelihood), _LEVELS.index(r.impact)) for r in ratings],
                 unit="Each risk placed by its likelihood and its impact",
                 source=table.source, note=table.note,
                 alt="; ".join(f"{n} {_text(r.risk)}: likelihood {r.likelihood}, impact {r.impact}"
                               for n, r in enumerate(ratings, start=1)))


def risk_matrix_svg(ratings: list[RiskRating]) -> Markup:
    """A 3x3 likelihood-by-impact matrix with each risk as a numbered dot.
    Built here from the ratings and the dots' numbers, never from agent text."""
    cell, left, top, bottom = 64, 72, 6, 40
    size = 3 * cell
    width, height = left + size + 4, top + size + bottom
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" class="matrix" role="img" '
             f'font-family="{_CHART_FONT}" font-size="11">']
    for li in range(3):
        for ii in range(3):
            x, y = left + li * cell, top + (2 - ii) * cell
            parts.append(f'<rect x="{x}" y="{y}" width="{cell}" height="{cell}" fill="{_SEVERITY_TINT[li + ii]}" '
                         f'stroke="#ffffff" stroke-width="2"/>')
    for i, level in enumerate(_LEVELS):
        name = level.capitalize()
        parts.append(f'<text x="{left + i * cell + cell / 2}" y="{top + size + 15}" text-anchor="middle" fill="{_MUTED}">{name}</text>')
        parts.append(f'<text x="{left - 7}" y="{top + (2 - i) * cell + cell / 2 + 4}" text-anchor="end" fill="{_MUTED}">{name}</text>')
    parts.append(f'<text x="{left + size / 2}" y="{height - 4}" text-anchor="middle" fill="{_INK}" font-weight="600">Likelihood</text>')
    parts.append(f'<text transform="translate(12,{top + size / 2}) rotate(-90)" text-anchor="middle" fill="{_INK}" '
                 f'font-weight="600">Impact</text>')
    placed: dict[tuple[int, int], list[int]] = {}
    for n, rating in enumerate(ratings, start=1):
        placed.setdefault((_LEVELS.index(rating.likelihood), _LEVELS.index(rating.impact)), []).append(n)
    for (li, ii), numbers in placed.items():
        rows = [numbers[i:i + 3] for i in range(0, len(numbers), 3)]
        for r, row in enumerate(rows):
            cy = top + (2 - ii) * cell + cell / 2 + (r - (len(rows) - 1) / 2) * 20
            for c, n in enumerate(row):
                cx = left + li * cell + cell / 2 + (c - (len(row) - 1) / 2) * 20
                parts.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="8.5" fill="{_ACCENT}"/>')
                parts.append(f'<text x="{cx:.1f}" y="{cy + 3.8:.1f}" text-anchor="middle" fill="#ffffff" '
                             f'font-size="10.5" font-weight="600">{n}</text>')
    parts.append("</svg>")
    return Markup("".join(parts))


def _split_label(text: str) -> tuple[str, str]:
    """ "Gate 1 (day 30): pass if ..." -> ("Gate 1 (day 30)", "pass if ..."). No short label: ("", text)."""
    head, colon, rest = text.partition(":")
    rest = rest.strip()
    if colon and rest and 0 < len(head.split()) <= LABEL_WORDS:
        return head.strip(), rest[0].upper() + rest[1:]  # the column's text now starts a sentence
    return "", text


def _columns(kind: str, items: Block) -> Block:
    """A list drawn as columns, each headed by its own short label: the
    recommendation's pillars or the decision gates on a track."""
    labels, bodies = zip(*(_split_label(item) for item in items.items)) if items.items else ((), ())
    return Block(kind, headers=list(labels), items=list(bodies))


def harvey_ball(fill: float | None) -> Markup:
    """A Harvey ball filled clockwise from the top. None draws an open dashed
    circle: not yet known. Built here from a number, never from agent text."""
    r = 5.2
    if fill is None:
        body = f'<circle cx="6" cy="6" r="{r}" fill="none" stroke="{_MUTED}" stroke-width="1" stroke-dasharray="2 1.5"/>'
    else:
        body = f'<circle cx="6" cy="6" r="{r}" fill="none" stroke="{_ACCENT}" stroke-width="1"/>'
        if fill >= 1:
            body += f'<circle cx="6" cy="6" r="{r}" fill="{_ACCENT}"/>'
        elif fill > 0:
            angle = 2 * math.pi * fill
            x, y = 6 + r * math.sin(angle), 6 - r * math.cos(angle)
            body += f'<path d="M6,6 L6,{6 - r:.2f} A{r},{r} 0 {int(fill > 0.5)} 1 {x:.2f},{y:.2f} Z" fill="{_ACCENT}"/>'
    return Markup(f'<svg xmlns="http://www.w3.org/2000/svg" class="ball" viewBox="0 0 12 12" role="img">{body}</svg>')


def _lines(text: str, per_line: int = SIDE_CHARS_PER_LINE) -> int:
    return math.ceil(len(text) / per_line) if text else 0


def _side_lines(block: Block) -> float:
    if block.kind == "subhead":
        return 2
    texts = block.items if block.kind in ("list", "callouts") else [block.text]
    return sum(_lines(t) + 0.5 for t in texts)  # half a line for the gap after each item


def _fit_side(slide: Slide) -> None:
    """Keep the side column to what fits beside the exhibit. When it does not
    fit, the slide takes the full-width layout: the side text goes under the
    exhibit, where the page can continue. Each key figure takes about three
    lines."""
    used = 3 * len(slide.figures) + sum(_side_lines(block) for block in slide.side)
    if used > SIDE_LINES and not slide.figures:
        slide.wide, slide.below, slide.side = True, slide.below + slide.side, []


def _after(blocks: list[Block], subhead: str) -> Block | None:
    """The list that follows a subhead, as the memo lays it out."""
    for i, block in enumerate(blocks[:-1]):
        if block.kind == "subhead" and block.text == subhead and blocks[i + 1].kind == "list":
            return blocks[i + 1]
    return None


def _decisions_slide(decisions: list[str], entry) -> Slide | None:
    if not decisions:
        return None
    title = _text(entry.action_title).rstrip(".") if entry is not None and entry.action_title.strip() else ""
    return Slide("decisions", title or "Decisions requested", main=[Block("list", items=decisions, ordered=True)])


def _appendix_slides(section: Section) -> list[Slide]:
    """An appendix section as pages: its text and first exhibit on the first, each further exhibit on its own."""
    pages: list[Slide] = []
    current = Slide(section.key, section.heading)
    for block in section.blocks:
        if block.kind in ("table", "chart"):
            if current.exhibit is not None:
                pages.append(current)
                current = Slide(f"{section.key}-{len(pages) + 1}", block.title)
            current.exhibit = block
            current.sticker, current.source, current.note = block.sticker, block.source, block.note
        else:
            current.main.append(block)
    pages.append(current)
    return pages


def slide_words(slide: Slide) -> int:
    """Words printed on a slide: what a reader has to get through on that page."""
    texts = [slide.title, slide.source, slide.note]
    texts += [f.label + " " + f.value for f in slide.figures]
    for block in [*slide.main, *slide.side, *slide.below, *([slide.exhibit] if slide.exhibit else [])]:
        texts += [block.text, block.title, block.unit, *block.items, *block.headers]
        texts += [cell.text for row in block.rows for cell in row]
    return sum(len(t.split()) for t in texts if t)


def summary_words(deck: DeckContext) -> int:
    """Words on the summary page: the answer, the key figures, the claims and the decisions."""
    texts = [deck.summary_title, *(f.label + " " + f.value for f in deck.figures),
             *(p.claim for p in deck.points), *deck.decisions]
    return sum(len(t.split()) for t in texts if t)


@dataclass
class DeckMeasure:
    """How a deck compares with strategy-firm reading decks."""

    pages: int
    median_words: float
    max_words: int
    visual: int
    summary_words: int


def measure_deck(report: FinalConsultingReport) -> DeckMeasure | None:
    """Words per body page, visual pages and summary words; None without a storyline."""
    if report.deck_outline is None or report.conversation_reply is not None:
        return None
    deck = deck_context(report)
    words = sorted(slide_words(s) for s in deck.slides)
    if not words:
        return None
    middle = len(words) // 2
    median = words[middle] if len(words) % 2 else (words[middle - 1] + words[middle]) / 2
    return DeckMeasure(len(words), median, words[-1], sum(s.visual for s in deck.slides), summary_words(deck))


def _block_text(block: Block) -> list[str]:
    """A block as the lines a reader of the page would take from it."""
    if block.kind == "p":
        return [block.text]
    if block.kind == "subhead":
        return [f"{block.text}:"]
    if block.kind == "callouts":
        return [f"Callout: {item}" for item in block.items]
    if block.kind == "list":
        return [f"{n}. {item}" if block.ordered else f"- {item}" for n, item in enumerate(block.items, start=1)]
    lines = [f"Exhibit: {block.title or 'untitled'}" + (f" ({block.unit})" if block.unit else "")]
    if block.kind in ("pillars", "track"):
        lines += [f"- {label}: {text}" if label else f"- {text}" for label, text in zip(block.headers, block.items)]
    elif block.kind == "chart":
        lines.append(block.alt or "[chart]")
    else:
        if block.kind == "matrix":
            lines.append(f"Matrix: {block.alt}")
        lines.append(" | ".join(block.headers))
        lines += [" | ".join(cell.alt or cell.text for cell in row) for row in block.rows]
    return lines


def _slide_text(slide: Slide) -> list[str]:
    lines = [f"## {slide.title}" + (f" [{slide.sticker}]" if slide.sticker else "")]
    for block in slide.main:
        lines += _block_text(block)
    if slide.exhibit is not None:
        lines += _block_text(slide.exhibit)
    lines += [f"Key figure: {f.label}: {f.value}" for f in slide.figures]
    for block in [*slide.side, *slide.below]:
        lines += _block_text(block)
    lines += [f"Source: {slide.source}"] if slide.source else []
    lines += [f"Note: {slide.note}"] if slide.note else []
    return lines + [""]


def deck_text(report: FinalConsultingReport) -> str:
    """The deck as a reader takes it in, page by page, for a judge that cannot
    see the PDF: the summary and body pages in full, with drawn marks and
    diagrams in words, and the appendix by page title."""
    deck = deck_context(report)
    lines = [f"# {deck.title}", "", f"## {deck.summary_title}"]
    lines += [f"Key figure: {f.label}: {f.value}" for f in deck.figures]
    lines += [f"{n}. {p.claim}" for n, p in enumerate(deck.points, start=1)]
    lines += ["Decisions requested:", *(f"- {d}" for d in deck.decisions), ""]
    for slide in deck.slides:
        lines += _slide_text(slide)
    if deck.appendix:
        lines += ["## Appendix", *(f"- {page.title}" for page in deck.appendix)]
    return "\n".join(lines).strip() + "\n"


def _deck_html(deck: DeckContext, summaries: list[tuple[tuple[float, float] | None, str]] | None = None) -> str:
    css = Markup((ASSETS_DIR / "deck.css").read_text(encoding="utf-8"))
    return _environment().get_template("deck.html.j2").render(
        doc=deck, css=css, summaries=summaries if summaries is not None else [(deck.summary_fit, "summary")])


def _pages_per_section(document) -> dict[str, int]:
    """How many pages each section of a laid-out document reaches, by its id."""
    counts: dict[str, int] = {}
    for page in document.pages:
        found: set[str] = set()
        stack = [page._page_box]
        while stack:
            box = stack.pop()
            element = getattr(box, "element", None)
            if element is not None and element.tag == "section" and getattr(box, "element_tag", "section") == "section":
                if element.get("id"):
                    found.add(element.get("id"))
                continue
            stack.extend(getattr(box, "children", ()))
        for anchor in found:
            counts[anchor] = counts.get(anchor, 0) + 1
    return counts


def fit_slides(deck: DeckContext) -> DeckContext:
    """Each body page and the summary at the largest step of FITS that keeps it on
    one page, measured in one layout of every page at every step. Needs the
    renderer; the appendix keeps the design size."""
    trial = [replace(slide, fit=fit, anchor=f"{slide.key}--{step}")
             for slide in deck.slides for step, fit in enumerate(FITS)]
    probe = replace(deck, slides=trial, appendix=[], point_targets=[""] * len(deck.points))
    pages = _pages_per_section(render_document(_deck_html(
        probe, summaries=[(fit, f"summary--{step}") for step, fit in enumerate(FITS)])))

    def best(key: str) -> tuple[float, float] | None:
        fitting = [fit for step, fit in enumerate(FITS) if pages.get(f"slide-{key}--{step}") == 1]
        return fitting[-1] if fitting else None

    return replace(deck, slides=[replace(slide, fit=best(slide.key)) for slide in deck.slides],
                   summary_fit=best("summary"))


def build_deck_html(report: FinalConsultingReport, *, run_id: str | None = None,
                    prepared_on: date | None = None) -> str:
    """The deck at its design size; build_deck_pdf fits each page to its slide."""
    return _deck_html(deck_context(report, run_id=run_id, prepared_on=prepared_on))


def build_deck_pdf(report: FinalConsultingReport, *, run_id: str | None = None,
                   prepared_on: date | None = None) -> bytes:
    deck = fit_slides(deck_context(report, run_id=run_id, prepared_on=prepared_on))
    return render_document(_deck_html(deck)).write_pdf()
