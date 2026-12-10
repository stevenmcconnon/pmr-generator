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
    allocation: dict[str, tuple[float, float]] = field(default_factory=dict)  # quarter -> (target, NAV) in $MM, if tabulated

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


# Limits written as a sentence where there is no compliance table: the words that identify each guideline,
# and the phrases that mark a ceiling, before the figure ("may not exceed 40%") or after it ("the 40% limit").
PROSE = {"sector": ("Sector concentration", ("sector", "property type")),
         "ex_us": ("Ex-US exposure", ("ex us", "non us", "outside the united states", "international")),
         "ltv": ("Leverage", ("leverage", "loan to value", "ltv"))}
_PCT = r"(\d+(?:\.\d+)?)\s*%"
CEILING = re.compile(r"(?:not (?:to )?exceed|no more than|no greater than|greater of|maximum of|limited to|limit of|up to|"
                     rf"capped at|below|less than)\s+(?:the\s+|a\s+)?{_PCT}"
                     rf"|{_PCT}\s+(?:[a-z-]+\s+)?(?:limit|constraint|maximum|cap|ceiling)\b", re.I)


def _prose_guidelines(prior: Prior, rel: str) -> None:
    for kind, (name, words) in PROSE.items():
        if prior.guideline(kind):
            continue
        found = next(((i, s, m) for i, page in enumerate(prior.pages, start=1) for para in page for s in _sentences(para)
                      if any(w in norm(s) for w in words) and (m := CEILING.search(s))), None)
        if not found:
            continue
        page_no, sentence, m = found
        if re.search(r"\b(?:greater|lesser|higher|lower) of\b|\bwhichever\b", sentence, re.I):
            # "the greater of 40% or the index plus 10%" is not one number; applying its first figure could print a
            # breach that is not one. The missing-limit blocker below then stands, with this as the reason.
            prior.issues.append(Issue("warning", f"limit_formula_{kind}", f"The {name.lower()} limit on page {page_no} of "
                                      f"{rel} is stated as a formula and was not applied: “{sentence[:200]}”", "Compliance",
                                      sources=[Source(rel, page=page_no)]))
            continue
        tail = sentence[m.start(m.lastindex):]  # "50% for the Core portfolio and 75% for the Tactical portfolio"
        limits = [float(x) for x in re.findall(_PCT, tail)]
        sleeves = [w.lower() for w in re.findall(r"%\s*(?:[a-z-]+\s+){0,2}?(?:for|in|on)\s+(?:the\s+)?([A-Za-z-]+)", tail)]
        if kind != "ltv":
            limits, sleeves = limits[:1], []
        elif len(sleeves) != len(limits):
            sleeves = []
        text = " / ".join(f"{n:g}%" + (f" {w.title()}" if sleeves else "") for n, w in zip(limits, sleeves or limits))
        src = Source(rel, page=page_no, note=f"guideline stated in a sentence: “{sentence[:160]}”")
        prior.guidelines.append(Guideline(kind, name, f"Maximum {text}", limits, sleeves, src))
        prior.issues.append(Issue("warning", f"limit_from_prose_{kind}", f"The {name.lower()} limit ({text}) was read from "
                                  f"a sentence on page {page_no} of {rel}, not from a compliance table: “{sentence[:200]}” "
                                  "Confirm it is the guideline.", "Compliance", needs_ack=True, sources=[src]))
    if prior.guidelines and not prior.guideline("return") and prior.objective and "benchmark" in norm(prior.objective.value):
        prior.guidelines.append(Guideline("return", "Return objective", prior.objective.value, [], [], prior.objective.source))


def load(path: Path, rel: str) -> Prior:
    with pymupdf.open(path) as doc:
        first = doc[0].get_text() if len(doc) else ""
        prior = Prior(rel, Quarter.in_text(first), _paragraphs(doc))
        tables = [(i + 1, t.extract()) for i, pg in enumerate(doc) for t in pg.find_tables().tables]
        raw = "\n".join(pg.get_text() for pg in doc)
    # the allocation history as last quarter's report printed it: rows of a quarter code followed by two amounts.
    # Fewer than three such rows is a chart's axis labels, not a table.
    rows = {q: (float(t.replace(",", "")), float(n.replace(",", ""))) for q, t, n in re.findall(
        r"^([1-4]Q\d{2})\s*\n\s*(\d[\d,]*(?:\.\d+)?)\s*\n\s*(\d[\d,]*(?:\.\d+)?)\s*$", raw, re.M)}
    prior.allocation = rows if len(rows) >= 3 else {}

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

    _prose_guidelines(prior, rel)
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
