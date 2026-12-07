"""Parse last quarter's PMR: the client's guideline limits, policy range, standing text and what was
previously reported. These are the client-specific values SPEC §1.18 says must come from the inputs.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

from .contracts import Fig, Issue, Quarter, Source, norm

REPORT_TITLE = "Performance Measurement Report"
_CODE = re.compile(r"""([A-Z][^\n("“]{3,120}?)\s*\(["“]([A-Z][A-Za-z0-9&]{1,11})["”]\)""")


@dataclass
class Guideline:
    kind: str  # sector | ex_us | ltv | return | other
    name: str
    limit_text: str
    limits: list[float]
    sleeve_order: list[str]  # for ltv: the sleeve word each limit applies to, in order
    source: Source


@dataclass
class Prior:
    file: str
    quarter: Quarter | None
    pages: list[list[str]] = field(default_factory=list)  # paragraphs per page, running header/footer removed
    client_code: str | None = None
    client_name: str | None = None
    guidelines: list[Guideline] = field(default_factory=list)
    allocation_range: Fig | None = None  # (low, high) % of plan assets
    intro: list[Fig] = field(default_factory=list)  # standing sentences that open the overview
    objective: Fig | None = None
    managers: list[Fig] = field(default_factory=list)
    disclosure: Fig | None = None
    contents: list[str] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join(p for page in self.pages for p in page)

    @property
    def has_content(self) -> bool:
        return len(self.pages) >= 3

    def guideline(self, kind: str) -> Guideline | None:
        return next((g for g in self.guidelines if g.kind == kind), None)


def peek(path: Path) -> tuple[Quarter | None, str, int] | None:
    """Cheap check used by discovery: (quarter, first-page text, page count) if this PDF is a PMR."""
    with pymupdf.open(path) as doc:
        first = doc[0].get_text() if len(doc) else ""
        return (Quarter.in_text(first), first, len(doc)) if REPORT_TITLE.casefold() in first.casefold() else None


LINE_GAP = 1.8  # points: lines of one paragraph sit closer than this; separate paragraphs and headings do not


def _page_paragraphs(page) -> list[str]:
    """Text blocks in reading order. Justified text can come back one block per line, so a block that starts
    at the same left edge directly under the previous one continues that paragraph."""
    out, last = [], None
    for b in sorted((b for b in page.get_text("blocks") if b[6] == 0), key=lambda b: (b[1], b[0])):
        text = " ".join(b[4].split())
        if last is not None and abs(b[0] - last[0]) < 1 and 0 <= b[1] - last[3] < LINE_GAP:
            out[-1] += " " + text
        else:
            out.append(text)
        last = b
    return out


def _paragraphs(doc) -> list[list[str]]:
    pages = [_page_paragraphs(pg) for pg in doc]
    strip_no = lambda s: re.sub(r"\d+", "#", s)  # noqa: E731
    seen = Counter(strip_no(p) for page in pages for p in set(page))
    running = {k for k, n in seen.items() if n >= max(3, len(pages) // 2)}  # header / footer lines
    return [[p for p in page if p and strip_no(p) not in running] for page in pages]


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z])", text) if s.strip()]


def _kind(name: str, limit: str) -> str:
    text = norm(name + " " + limit)
    for kind, words in (("ltv", ("leverage", "loan")), ("ex us", ("ex us", "location", "geograph")),
                        ("sector", ("sector", "property type")), ("return", ("return", "benchmark"))):
        if any(w in text for w in words):
            return kind.replace(" ", "_")
    return "other"


def load(path: Path, rel: str) -> Prior:
    with pymupdf.open(path) as doc:
        first = doc[0].get_text() if len(doc) else ""
        prior = Prior(rel, Quarter.in_text(first), _paragraphs(doc))
        tables = [(i + 1, t.extract()) for i, pg in enumerate(doc) for t in pg.find_tables().tables]

    # a report defines many terms this way ("NOI", "LTV"); the client is the one named on the cover
    m = next((m for m in _CODE.finditer(prior.text) if norm(m.group(1)) in norm(first)), None)
    if m:
        prior.client_name, prior.client_code = " ".join(m.group(1).split()), m.group(2)

    for page_no, rows in tables:
        head = [norm(x or "") for x in rows[0]]
        if not {"guideline", "limit"} <= set(head):
            continue
        gi, li = head.index("guideline"), head.index("limit")
        ai = head.index("actual") if "actual" in head else None
        for row in rows[1:]:
            name, limit = (row[gi] or "").strip(), (row[li] or "").strip()
            nums = [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)\s*%", limit)]
            words = re.findall(r"%\s*([A-Za-z]+)", row[ai] or "") if ai is not None else []
            prior.guidelines.append(Guideline(_kind(name, limit), name, limit, nums, [w.lower() for w in words],
                                              Source(rel, page=page_no, note=f"compliance table, '{name}'")))

    for i, page in enumerate(prior.pages, start=1):
        src = lambda note: Source(rel, page=i, note=note)  # noqa: E731
        for k, para in enumerate(page):
            if m := re.search(r"allowable range of\s+(\d+(?:\.\d+)?)\s*%?\s*[–-]\s*(\d+(?:\.\d+)?)\s*%", para):
                prior.allocation_range = Fig((float(m.group(1)), float(m.group(2))), src("allowable range"))
            if not prior.intro and prior.client_code and f'("{prior.client_code}")' in para.replace("“", '"').replace("”", '"'):
                keep = []
                for s in _sentences(para):
                    if re.match(r"since inception", s, re.I):
                        break
                    keep.append(s)
                prior.intro = [Fig(s, src("overview, standing sentence")) for s in keep]
            for s in _sentences(para):
                if prior.objective is None and re.match(r"The Portfolio seeks", s):
                    prior.objective = Fig(s, src("overview, return objective"))
            if norm(para) == "portfolio managers":
                lines = [x for p in page[k + 1:] for x in p.split("  ") if x.strip()]
                people = re.split(r"\s(?=[A-Z][\w'.-]+ [A-Z][\w'.-]+,)", " ".join(" ".join(lines).split()))
                prior.managers = [Fig(p.strip(), src("portfolio managers")) for p in people if "@" in p]
            if para.startswith("Disclosure Statements") or para.endswith("Disclosure Statements"):
                body = " ".join(page[k + 1:]).strip()
                if body:
                    prior.disclosure = Fig(body, src("disclosure statements"))
            if any(norm(p) == "contents" for p in page):
                prior.contents += re.findall(r"\b\d+\.\s+(.+?)(?=\s+\d+\.\s|$)", para)

    if prior.has_content:
        for kind, label in (("sector", "sector concentration"), ("ex_us", "Ex-US exposure"), ("ltv", "leverage")):
            g = prior.guideline(kind)
            if g is None or not g.limits:
                prior.issues.append(Issue("blocker", f"limit_missing_{kind}",
                                          f"The {label} limit could not be read from {rel}; that compliance check "
                                          "cannot be completed.", "Compliance"))
        if prior.allocation_range is None:
            prior.issues.append(Issue("warning", "range_missing", f"No allowable allocation range found in {rel}; "
                                      "the overview omits it.", "Portfolio Overview"))
    return prior
