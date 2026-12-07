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


def check(draft: Draft, pdf: Path | None, root: Path, started: dict[str, int] | None = None) -> list[Issue]:
    """`started` is the page each block begins on, from the renderer; with it a figure is looked for only where
    its own block was drawn, so the recorded page is exact and a figure cannot be "found" somewhere else."""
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

    pages = []
    if pdf and pdf.exists():
        with pymupdf.open(pdf) as doc:
            pages = [_squash(pg.get_text()) for pg in doc]
    order = [b for s in draft.sections for b in s.blocks]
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
                    # markers and bold tags are stripped; long passages are matched on their opening words
                    needle = _squash(plain_text(display))[:40]
                    c.page = next((i for i in range(first, last + 1) if needle in pages[i - 1]), None)
                    if c.page is None:
                        bad("not_in_output", f"{c.text} ({display}) was not found in the rendered PDF.", s.title)
    return issues
