#!/usr/bin/env python
"""Render a saved report to a .pptx so the deck can be looked at.

The exporter is the one part of this app whose output cannot be judged from a
test assertion: a page can satisfy every check and still be unreadable. This
script spends no money and calls no API. It takes a report that already exists
and renders it, so a layout change can be seen before it ships, and prints the
page plan: each page's title, the fit step it takes, and its continuation pages.

    python scripts/preview_deck.py --report examples/runs/<case>.run.json
    python scripts/preview_deck.py --report path/to/report.json --out deck.pptx

It accepts either a recorded demo run (`{"name": ..., "report": {...}}`) or a
bare `FinalConsultingReport` document. Output defaults to `outputs/`, which is
gitignored.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.schemas import FinalConsultingReport  # noqa: E402
from utils.deck_pdf_exporter import deck_context  # noqa: E402
from utils.pptx_exporter import build_pptx_report, plan_pages  # noqa: E402


def load_report(path: Path) -> FinalConsultingReport:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(payload, dict) and "report" in payload:
        payload = payload["report"]
    return FinalConsultingReport.model_validate(payload)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--report", required=True, type=Path, help="Path to a report or recorded run JSON")
    parser.add_argument("--out", type=Path, help="Where to write the .pptx (default: outputs/<name>.pptx)")
    args = parser.parse_args()

    if not args.report.exists():
        parser.error(f"Report not found: {args.report}")

    report = load_report(args.report)
    deck = build_pptx_report(report)
    out = args.out or Path("outputs") / f"{args.report.stem}.pptx"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(deck)

    pages = plan_pages(deck_context(report))
    print(f"Wrote {out} ({len(deck):,} bytes, {len(pages)} pages)")
    for number, page in enumerate(pages, start=1):
        title = page.title or page.kind
        step = f"type {page.step[0]:.2f}, space {page.step[1]:.2f}" if page.kind in ("summary", "body") else ""
        print(f"  {number:02d}. {title[:90]}{'  [' + step + ']' if step else ''}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
