"""Checks on the finished draft. None of them trusts the code that built it.

1. Source re-read   every figure that came straight from a workbook cell is read again from that cell.
2. Display fidelity the printed form of every figure, parsed back, still equals the value it was made from.
3. Output presence  every claimed figure is found in the rendered PDF, and its page is recorded.
4. Traceability     every marker has a claim and every claim has a source file; a figure a reviewer typed
                    has no source in the inputs, so it must be confirmed before finalization.
"""

from __future__ import annotations

from pathlib import Path

import openpyxl
import pymupdf

from . import fmt
from .contracts import Issue
from .report import MARKER, Draft, plain_text


def _squash(text: str) -> str:
    return "".join(text.split())


def _characters(page) -> list[tuple[float, float, str]]:
    """Glyph centers avoid counting text in neighboring cells that merely touches a rectangle."""
    return [((x0 + x1) / 2, (y0 + y1) / 2, ch["c"])
            for block in page.get_text("rawdict")["blocks"] if block["type"] == 0
            for line in block["lines"] for span in line["spans"] for ch in span["chars"]
            for x0, y0, x1, y1 in [ch["bbox"]]]


def check(draft: Draft, pdf: Path | None, root: Path, started: dict[str, int] | None = None,
          regions: dict | None = None) -> list[Issue]:
    """Check prose and table figures inside their drawn rectangles, including wrapping and page breaks."""
    issues: list[Issue] = []
    claims = {c.id: c for c in draft.claims}
    books: dict[str, openpyxl.Workbook] = {}
    bad = lambda code, msg, section=None: issues.append(Issue("blocker", code, msg, section))  # noqa: E731

    for c in draft.claims:
        if not c.sources or not all(s.file for s in c.sources):
            bad("no_source", f"Figure {c.id} ({c.text}) has no source locator.", c.section)
        src = c.sources[0] if len(c.sources) == 1 else None
        if c.kind == "flash" and src and src.sheet and src.cell and isinstance(c.value, float):
            if src.file not in books:
                books[src.file] = openpyxl.load_workbook(root / src.file, data_only=True)
            cell = books[src.file][src.sheet][src.cell].value
            c.verified = isinstance(cell, (int, float)) and float(cell) == c.value
            if not c.verified:
                bad("source_mismatch", f"{c.text}: the report holds {c.value} but {src.locator()} holds {cell!r}.", c.section)

    pages, characters = [], []
    if pdf and pdf.exists():
        with pymupdf.open(pdf) as doc:
            pages = [_squash(pg.get_text()) for pg in doc]
            if regions is not None:
                characters = [_characters(pg) for pg in doc]
    order = [b for s in draft.sections for b in s.blocks]

    def read_boxes(boxes):
        return _squash("".join(ch for page, (x0, y0, x1, y1) in boxes
                              for x, y, ch in characters[page - 1] if x0 <= x <= x1 and y0 <= y <= y1))

    for s in draft.sections:
        for b in s.blocks:
            first = (started or {}).get(b.id, 1)
            after = order[order.index(b) + 1] if b is not order[-1] else None
            last = (started or {}).get(after.id, len(pages)) if after else len(pages)  # a block ends where the next begins
            cells = [b.text] + [x for row in (b.rows or []) for x in row] + list(b.data.get("categories", []))
            for cid, display in MARKER.findall("\n".join(cells)):
                c = claims.get(cid)
                if c is None:
                    bad("unknown_claim", f"'{display}' in {s.title} refers to claim {cid}, which is not in the manifest.", s.title)
                    continue
                parsed = fmt.parse(display) if isinstance(c.value, float) and c.kind in ("flash", "computed", "ic_log") else None
                if parsed and abs(parsed[0] - c.value) > parsed[1] * (1 + 1e-9) + 1e-9:
                    bad("display_mismatch", f"{c.text} is printed as {display} but the value is {c.value}.", s.title)
                if c.kind == "reviewer" and any(ch.isdigit() for ch in display):
                    issues.append(Issue("warning", "untraced_figure", f"A reviewer typed a figure into {s.title} that has no "
                                        f"source in the inputs: “{display[:120]}”. Confirm it or remove it.", s.title, needs_ack=True))
                if pages:
                    needle = _squash(plain_text(display))
                    if regions is not None and b.kind == "table":
                        boxes = regions.get(cid, [])
                        c.page = boxes[0][0] if boxes and read_boxes(boxes) == needle else None
                    elif regions is not None and b.kind != "chart":
                        boxes = regions.get(f"prose:{b.id}", [])
                        if boxes and read_boxes(boxes) == _squash(plain_text(b.text)):
                            block_pages = sorted({page for page, _ in boxes})
                            c.page = next((page for page in block_pages if needle in read_boxes(
                                [box for box in boxes if box[0] == page])), None)
                            if c.page is None:
                                c.page = block_pages[0]  # the claim itself spans a page break
                        else:
                            c.page = None
                    else:
                        # Plot labels and older reports lack individually tracked text rectangles.
                        c.page = next((i for i in range(first, last + 1) if needle[:40] in pages[i - 1]), None)
                    if c.page is None:
                        where = "did not match at its rendered location" if regions is not None and b.kind != "chart" else "was not found in the rendered PDF"
                        bad("not_in_output", f"{c.text} ({display}) {where}.", s.title)
    return issues
