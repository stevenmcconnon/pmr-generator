"""Find the right files for a client and quarter in a shared drop folder (SPEC §1.20).

Every file is classified by what it contains, not by its name, with cheap local checks only.
The result includes an inventory saying what each file is and why it was used or ignored.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

import openpyxl
import pymupdf
from pptx import Presentation

from . import flash, ic_log, prior_report
from .contracts import Issue, Quarter, Source, norm


DECK_WORDS = re.compile(r"\b(?:outlook|house view|market (?:update|review|commentary))\b")


@dataclass
class FileInfo:
    rel: str
    kind: str  # flash | flash_pdf | prior_pmr | ic_log | allocation | deck | manager_report | scanned | unknown | unreadable
    client: str | None = None
    quarter: Quarter | None = None
    has_data: bool = True
    text: str = ""  # first-page text for PDFs
    labels: frozenset[str] = frozenset()  # first-column labels, for workbooks
    decision: str = "ignored: not needed for this report"
    parsed: object = None  # a prior report read during discovery, kept so it is not read twice


@dataclass
class Inputs:
    root: Path
    quarter: Quarter
    client_name: str | None = None
    client_code: str | None = None
    client_evidence: list[str] = field(default_factory=list)
    flash: str | None = None
    flash_pdf: str | None = None
    prior: str | None = None
    deck: str | None = None
    allocation: list[str] = field(default_factory=list)
    ic_logs: list[str] = field(default_factory=list)
    manager_reports: list[str] = field(default_factory=list)
    inventory: list[FileInfo] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)

    def path(self, rel: str) -> Path:
        return self.root / rel


def _classify(path: Path, rel: str) -> FileInfo:
    ext = path.suffix.lower()
    if ext in (".xlsx", ".xlsm"):
        if peeked := flash.peek(path):
            name, quarter, has_data = peeked
            return FileInfo(rel, "flash", name, quarter, has_data, labels=_first_column(path))
        if ic_log.is_log(path):
            return FileInfo(rel, "ic_log")
        if _is_allocation(path):
            return FileInfo(rel, "allocation")
    elif ext == ".pdf":
        if peeked := prior_report.peek(path):
            quarter, text, pages = peeked
            return FileInfo(rel, "prior_pmr", None, quarter, pages >= 3, text)
        with pymupdf.open(path) as doc:
            text = "\n".join(pg.get_text() for pg in doc[:2])
            quarter = Quarter.in_text(text)
            landscape = len(doc) > 0 and all(pg.rect.width > pg.rect.height for pg in doc)
        from_manager = any(norm(part) == "manager reports" for part in Path(rel).parts[:-1])
        if not text.strip():
            # A scan is reported, not read. SPEC §1.21 limits PDF reading to three libraries, and §1.16 treats a number
            # a model transcribed as ungrounded, so a model is not used as OCR. docling's OCR is the permitted route.
            return FileInfo(rel, "scanned" if from_manager else "unreadable", quarter=_quarter_in_name(rel),
                            decision="ignored: the PDF has no text layer (a scan)")
        if from_manager:
            return FileInfo(rel, "manager_report", None, quarter or _quarter_in_name(rel), text=text)
        if "portfolio composition" in text.casefold():
            return FileInfo(rel, "flash_pdf", None, quarter, text=text)
        if landscape and DECK_WORDS.search(norm(text + " " + Path(rel).stem)):  # slides exported to PDF
            return FileInfo(rel, "deck", None, quarter or _quarter_in_name(rel))
    elif ext == ".pptx":
        text = "\n".join(sh.text_frame.text for s in Presentation(path).slides for sh in s.shapes if sh.has_text_frame)
        if DECK_WORDS.search(norm(text + " " + Path(rel).stem)):
            return FileInfo(rel, "deck", None, Quarter.in_text(text) or _quarter_in_name(rel))
    return FileInfo(rel, "unknown", decision="ignored: not a recognised input")


def _quarter_in_name(rel: str) -> Quarter | None:
    m = re.search(r"(?<![0-9A-Za-z])([1-4]Q\d{2})(?![0-9])", Path(rel).stem, re.I)
    return Quarter.parse(m.group(1)) if m else None


def _first_column(path: Path) -> frozenset[str]:
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        return frozenset(str(r[0]).strip() for ws in wb.worksheets
                         for r in ws.iter_rows(max_col=1, values_only=True) if isinstance(r[0], str))
    finally:
        wb.close()


def _is_allocation(path: Path) -> bool:
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        heads = [" ".join(norm(v) for v in row if isinstance(v, str))
                 for ws in wb.worksheets for row in ws.iter_rows(max_row=5, values_only=True)]
        return any("target allocation" in h and "net asset value" in h for h in heads)
    finally:
        wb.close()


def _acronym(name: str) -> str:
    return "".join(w[0] for w in re.findall(r"[A-Za-z][A-Za-z']*", name) if w[0].isupper())


def _resolve_client(arg: str, files: list[FileInfo], root: Path) -> tuple[str | None, str | None, list[str], list[Issue]]:
    """Map the run parameter (short code or full name) to the client's full name using the inputs only."""
    evidence: dict[str, list[str]] = {}
    codes: dict[str, str] = {}
    add = lambda name, why: evidence.setdefault(name, []).append(why)  # noqa: E731
    names = {f.client for f in files if f.kind == "flash" and f.client}
    for f in files:
        if f.kind == "prior_pmr":
            if not f.has_data:
                continue
            p = f.parsed = prior_report.load(root / f.rel, f.rel)
            m_name, m_code = p.client_name, p.client_code
            if m_name and m_code:
                names.add(m_name)
                codes[norm(m_name)] = m_code
                f.client = m_name
                if norm(arg) == norm(m_code):
                    add(m_name, f"{f.rel} defines (\"{m_code}\") for this name")
    for f in files:
        if f.kind != "flash" or not f.client:
            continue
        if norm(arg) == norm(f.client):
            add(f.client, f"{f.rel} is titled with this name")
        for label in f.labels:
            if label.split() and norm(label.split()[0]) == norm(arg) and len(label.split()) > 1:
                add(f.client, f"{f.rel} has a row labelled '{label}'")
                codes.setdefault(norm(f.client), label.split()[0])
                break
        if norm(arg) in {norm(t) for t in re.split(r"[_\-\s.]+", Path(f.rel).stem)}:
            add(f.client, f"filename {f.rel} carries the code")
        if _acronym(f.client).casefold() == arg.strip().casefold():
            add(f.client, f"initials of the name in {f.rel}")
    by_norm: dict[str, list[str]] = {}
    for name in evidence:
        by_norm.setdefault(norm(name), []).append(name)
    if len(by_norm) == 1:
        name = next(iter(evidence))
        code = codes.get(norm(name)) or (arg.strip() if norm(arg) != norm(name) else None)
        return name, code, [w for ws in evidence.values() for w in ws], []
    if not by_norm:
        seen = ", ".join(sorted(names)) or "none"
        return None, None, [], [Issue("blocker", "client_unknown", f"Client '{arg}' could not be matched to any "
                                      f"client in the inputs folder. Clients found: {seen}.")]
    return None, None, [], [Issue("blocker", "client_ambiguous", f"Client '{arg}' matches more than one client: "
                                  + "; ".join(f"{n} ({', '.join(w)})" for n, w in evidence.items()) + ".")]


def packages(root: Path) -> list[dict]:
    """The client-and-quarter pairs that have a flash workbook in the folder, latest quarter first, for a pick list."""
    files = []
    for path in sorted(p for p in root.rglob("*.xlsx") if not p.name.startswith(("~$", "."))):
        try:
            files.append(_classify(path, path.relative_to(root).as_posix()))
        except Exception:  # an unreadable workbook is simply not offered
            continue
    found = {}
    for f in files:
        if f.kind == "flash" and f.client and f.quarter:
            code = _resolve_client(f.client, files, root)[1] or _acronym(f.client)
            found[(-f.quarter.year, -f.quarter.q, f.client)] = {"client": code, "quarter": f.quarter.code, "name": f.client}
    return [found[k] for k in sorted(found)]


def discover(root: Path, client: str, quarter: Quarter) -> Inputs:
    inp = Inputs(root, quarter)
    for path in sorted(p for p in root.rglob("*") if p.is_file() and not p.name.startswith(("~$", "."))):
        rel = path.relative_to(root).as_posix()
        try:
            inp.inventory.append(_classify(path, rel))
        except Exception as exc:  # a corrupt file must not stop the run
            inp.inventory.append(FileInfo(rel, "unreadable", decision=f"ignored: could not be opened ({type(exc).__name__})"))
    inp.client_name, inp.client_code, inp.client_evidence, issues = _resolve_client(client, inp.inventory, root)
    inp.issues += issues
    if inp.client_name is None:
        return inp
    mine = lambda f: f.client is not None and norm(f.client) == norm(inp.client_name)  # noqa: E731
    mentions = lambda f: norm(inp.client_name) in norm(f.text)  # noqa: E731

    def pick(kind: str, ok, why_not) -> list[FileInfo]:
        chosen = []
        for f in inp.inventory:
            if f.kind == kind:
                if ok(f):
                    chosen.append(f)
                    f.decision = f"used as {kind.replace('_', ' ')}"
                else:
                    f.decision = "ignored: " + why_not(f)
        return chosen

    def why_not(f: FileInfo) -> str:
        if f.client and not mine(f):
            return f"other client ({f.client})"
        if f.quarter and f.quarter != quarter:
            return f"other quarter ({f.quarter.code})"
        return "no data in the file" if not f.has_data else "quarter could not be determined"

    flashes = pick("flash", lambda f: mine(f) and f.quarter == quarter and f.has_data, why_not)
    if len(flashes) == 1:
        inp.flash = flashes[0].rel
    elif not flashes:
        inp.issues.append(Issue("blocker", "flash_missing", f"No flash workbook with data was found for "
                                f"{inp.client_name}, {quarter.label}. No figures can be produced."))
    else:
        inp.issues.append(Issue("blocker", "flash_duplicate", "More than one flash workbook matches this client and "
                                "quarter: " + ", ".join(f.rel for f in flashes) + ". Remove or rename one."))

    priors = pick("prior_pmr", lambda f: f.has_data and f.quarter and (f.quarter.year, f.quarter.q) <
                  (quarter.year, quarter.q) and (mine(f) or mentions(f)),
                  lambda f: "archived stub with no content" if not f.has_data else why_not(f))
    if priors:
        best = max(priors, key=lambda f: (f.quarter.year, f.quarter.q))
        for f in priors:
            if f is not best:
                f.decision = "ignored: an older report; the most recent prior report is used"
        inp.prior = best.rel
        if best.quarter != quarter.prev():
            inp.issues.append(Issue("warning", "prior_not_adjacent", f"The most recent prior report is {best.quarter.code}, "
                                    f"not {quarter.prev().code}; quarter-over-quarter text should be checked."))
    else:
        inp.issues.append(Issue("blocker", "prior_missing", f"No prior PMR with content was found for {inp.client_name}. "
                                "Guideline limits and standing text cannot be read, so compliance cannot be completed.",
                                "Compliance"))

    inp.ic_logs = [f.rel for f in pick("ic_log", lambda f: True, why_not)]
    if not inp.ic_logs:
        inp.issues.append(Issue("blocker", "ic_log_missing", "No Investment Committee log was found; commitments "
                                "approved but not closed cannot be counted.", "Recent Investment Activity"))
    decks = pick("deck", lambda f: f.quarter == quarter, why_not)
    if decks:
        hashes = {hashlib.sha256(inp.path(f.rel).read_bytes()).digest() for f in decks}
        if len(hashes) == 1:
            inp.deck = decks[0].rel
            for f in decks[1:]:
                f.decision = f"ignored: identical to {inp.deck}"
        else:
            for f in decks:
                f.decision = "ignored: competing market outlooks for the same quarter"
            inp.issues.append(Issue("warning", "deck_ambiguous", f"Multiple different market outlooks match {quarter.label}: "
                                    + ", ".join(f.rel for f in decks) + ". Keep the intended outlook and generate again.",
                                    "Market Update", needs_ack=True, sources=[Source(f.rel) for f in decks]))
    if not decks:
        inp.issues.append(Issue("warning", "deck_missing", f"No market outlook deck was found for {quarter.label}; "
                                "the Market Update has no house-view content.", "Market Update"))
    inp.allocation = [f.rel for f in pick("allocation", lambda f: True, why_not)]
    if not inp.allocation:
        inp.issues.append(Issue("warning", "allocation_missing", "No allocation history workbook was found; the "
                                "Allocation Over Time exhibit is omitted.", "Allocation Over Time"))
    pdfs = pick("flash_pdf", lambda f: f.quarter == quarter and mentions(f), why_not)
    inp.flash_pdf = pdfs[0].rel if pdfs else None
    inp.manager_reports = [f.rel for f in pick("manager_report", lambda f: f.quarter == quarter, why_not)]
    for f in inp.inventory:
        if f.kind == "scanned" and f.quarter in (quarter, None):
            inp.issues.append(Issue("warning", "no_text_layer", f"{f.rel} is a scanned document with no readable text and was "
                                    "not used. If it is a manager report for a featured fund, its commentary is missing."))
    return inp
