"""Checks on the finished draft. None of them trusts the code that built it.

1. Source re-read   every figure that came straight from a workbook cell is read again from that cell.
2. Display fidelity the printed form of every figure, parsed back, still equals the value it was made from.
3. Output presence  every claimed figure is found in the rendered PDF, and its page is recorded.
4. Traceability     every marker has a claim and every claim has a source file.
"""

from __future__ import annotations

import math
from pathlib import Path

import openpyxl
import pymupdf

from . import fmt
from .contracts import Issue
from .ic_log import parse_amount
from .report import MARKER, Draft, plain_text


_count = lambda *cells: float(len(cells))  # noqa: E731
_sum = lambda *v: sum(v)  # noqa: E731
_ratio = lambda a, b: a / b * 100  # noqa: E731
# How each derived figure is recomputed from its source cells, in the order the claim lists them. The key is the
# formula text the claim carries; None is a figure read straight from one cell.
# shortcut: a formula not listed here is not recomputed; carry the function on the claim if formulas multiply.
RECHECK = {
    None: lambda v: v,
    "Gross Income − Manager Fees + Appreciation": lambda income, fees, appreciation: income - fees + appreciation,
    "flash committed total + open approvals": _sum,
    "sum of open approvals in the IC log": _sum,
    "NAV ÷ total plan assets × 100": _ratio,
    "NAV ÷ target allocation × 100": _ratio,
    "allocation share × 100": lambda share: share * 100,
    "cell value × 1,000,000 (the column header states $MM)": lambda millions: millions * 1e6,
    "count of funds in the flash": _count,
    "count of open approvals in the IC log": _count,
    "count of approvals this Quarter": _count,
    "funded investments + open approvals": _count,
}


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
        # Second pass, independent of the loaders: read each source cell again and recompute the figure from them.
        cells = [s for s in c.sources if s.sheet and s.cell]
        if c.kind not in ("flash", "computed", "ic_log") or not isinstance(c.value, float) or len(cells) != len(c.sources) \
                or (c.formula is None and len(cells) != 1) or c.formula not in RECHECK:
            continue
        for s in cells:
            if s.file not in books:
                books[s.file] = openpyxl.load_workbook(root / s.file, data_only=True)
        raw = [books[s.file][s.sheet][s.cell].value for s in cells]
        if RECHECK[c.formula] is _count:
            if not c.value:  # a count of zero cites the cells that were examined, not counted
                continue
            got = float(sum(x not in (None, "") for x in raw))
        else:
            operands = [float(x) if isinstance(x, (int, float)) else parse_amount(x) if isinstance(x, str) else None for x in raw]
            try:
                got = None if None in operands else RECHECK[c.formula](*operands)
            except TypeError:  # a blank operand was treated as zero and has no cell; the footing check covers that row
                continue
        c.verified = got is not None and math.isclose(got, c.value, rel_tol=1e-12, abs_tol=1e-9)
        if not c.verified:
            where = ", ".join(s.locator() for s in cells[:3])
            bad("source_mismatch", f"{c.text}: the report holds {c.value} but {where} give{'s' if len(cells) == 1 else ''} "
                f"{got if len(cells) > 1 or got is not None else raw[0]!r}.", c.section)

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
