"""Read the firm-wide Investment Committee logs and work out this client's commitments (SPEC §1.6, §1.7)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import openpyxl

from . import contracts as c
from .contracts import Issue, Quarter, Source, norm
from .entities import Resolver, canonical

_UNITS = {"thousand": 1e3, "k": 1e3, "million": 1e6, "mm": 1e6, "m": 1e6, "billion": 1e9, "bn": 1e9}


@dataclass
class Decision:
    when: date
    category: str
    client: str
    fund: str
    text: str
    action: str
    order: int  # row position, used only to break ties between same-day decisions
    sources: dict[str, Source]  # column label -> cell

    @property
    def amount(self) -> float | None:
        return parse_amount(self.text)


@dataclass
class Commitment:
    fund: str
    amount: float | None
    approved: Decision
    funded: bool = False  # already carried in the flash


@dataclass
class Reversal:
    fund: str
    amount: float | None
    approved: Decision
    reversed: Decision
    previously_reported: bool

    @property
    def reason(self) -> str | None:
        """The log's own explanation: the text after the semicolon, quoted as written."""
        tail = self.reversed.text.partition(";")[2].strip().rstrip(".")
        return tail or None


@dataclass
class Activity:
    new: list[Commitment] = field(default_factory=list)  # approved this quarter, largest first
    open: list[Commitment] = field(default_factory=list)  # approved, not closed, not reversed at quarter-end
    reversals: list[Reversal] = field(default_factory=list)  # withdrawn or lapsed this quarter
    issues: list[Issue] = field(default_factory=list)
    examined: list[Source] = field(default_factory=list)  # the client's commitment rows, so a count of zero has a source
    notes: dict[str, Decision] = field(default_factory=dict)  # fund key -> what else the committee recorded this quarter


def parse_amount(text: str) -> float | None:
    m = re.search(r"(?:USD|US\$|\$)\s*([\d][\d,]*(?:\.\d+)?)\s*(thousand|million|billion|mm|bn|m|k)?\b", text or "", re.I)
    if not m:
        return None
    return float(m.group(1).replace(",", "")) * _UNITS.get((m.group(2) or "").lower(), 1)


def _as_date(v: object) -> date | None:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%d %B %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(str(v).strip(), fmt).date()
        except ValueError:
            pass
    return None


def is_log(path: Path) -> bool:
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        return any(_header_row(ws) for ws in wb.worksheets)
    finally:
        wb.close()


def _header_row(ws) -> tuple[int, dict[str, int]] | None:
    want = {norm(x) for x in c.IC_COLUMNS}
    for r, row in enumerate(ws.iter_rows(max_row=15, values_only=True), start=1):
        cols = {norm(v): i for i, v in enumerate(row) if isinstance(v, str)}
        if want <= set(cols):
            return r, cols
    return None


def load(paths: list[tuple[Path, str]]) -> tuple[list[Decision], list[Issue]]:
    """Every decision row from every log file. The logs are not sorted, so nothing here relies on row order."""
    out, issues = [], []
    for path, rel in paths:
        wb = openpyxl.load_workbook(path, data_only=True)
        for ws in wb.worksheets:
            head = _header_row(ws)
            if not head:
                continue
            r0, cols = head
            for row in ws.iter_rows(min_row=r0 + 1):
                get = lambda label: row[cols[norm(label)]]  # noqa: E731
                if all(x.value is None for x in row):
                    continue
                when = _as_date(get("Meeting Date").value)
                if when is None:
                    issues.append(Issue("warning", "ic_bad_date", f"{rel} row {row[0].row}: meeting date "
                                        f"{get('Meeting Date').value!r} could not be read; the row was excluded."))
                    continue
                text = lambda label: str(get(label).value or "").strip()  # noqa: E731
                out.append(Decision(when, text("Recommendation Category"), text("Client"), text("Fund"),
                                    text("Recommendation"), text("Committee Action"), len(out),
                                    {x: Source(rel, ws.title, get(x).coordinate) for x in c.IC_COLUMNS}))
    return out, issues


def activity(decisions: list[Decision], client_names: list[str], quarter: Quarter,
             holdings: Resolver, prior_text: str) -> Activity:
    """Apply the four filters of SPEC §1.7 and track each approval through later withdrawals and lapses."""
    act = Activity()
    clients = {canonical(n)[0] for n in client_names if n}  # same rules as funds: "C.P.E.R.S." is CPERS
    mine = [d for d in decisions if canonical(d.client or "")[0] in clients and norm(d.category) == c.IC_COMMITMENT
            and d.when <= quarter.end]
    act.examined = [d.sources["Committee Action"] for d in mine]
    for d in sorted(decisions, key=lambda d: (d.when, d.order)):  # e.g. the wind-down of a fund the client holds
        if (canonical(d.client or "")[0] in clients and norm(d.category) != c.IC_COMMITMENT and d.fund
                and norm(d.action) == c.IC_APPROVED and quarter.start <= d.when <= quarter.end):
            act.notes[canonical(d.fund)[0]] = d
    by_fund: dict[str, list[Decision]] = {}
    for d in sorted(mine, key=lambda d: (d.when, d.order)):
        by_fund.setdefault(canonical(d.fund)[0], []).append(d)

    for events in by_fund.values():
        live: Decision | None = None
        for d in events:
            action = norm(d.action)
            if action == c.IC_APPROVED:
                live = d
            elif action in c.IC_REVERSALS:
                if live and quarter.start <= d.when:
                    if live.when < quarter.start:
                        reported = canonical(d.fund)[0] in canonical(prior_text)[0]
                        act.reversals.append(Reversal(live.fund, live.amount, live, d, reported))
                    else:
                        act.issues.append(Issue("warning", "ic_same_quarter_reversal",
                                                f"{d.fund} was approved and then {action} within the Quarter; it is "
                                                "not listed as a new commitment and was never reported to the client.",
                                                "Recent Investment Activity", sources=[d.sources["Committee Action"]]))
                live = None
            elif action not in c.IC_NO_DECISION:
                act.issues.append(Issue("warning", "ic_unknown_action",
                                        f"Committee Action {d.action!r} for {d.fund} is not a known value; the row was "
                                        "excluded from all totals and needs review.", "Recent Investment Activity",
                                        needs_ack=True, sources=[d.sources["Committee Action"]]))
        if live is None:
            continue
        match = holdings.resolve(live.fund, f"{live.sources['Fund'].locator()}")
        if match.status == "ambiguous":
            act.issues.append(Issue("warning", "ic_fund_ambiguous",
                                    f"IC log fund '{live.fund}' is {match.reason}. It is treated as not yet funded; "
                                    "confirm before finalizing.", "Recent Investment Activity", needs_ack=True,
                                    sources=[live.sources["Fund"]]))
        item = Commitment(live.fund, live.amount, live, funded=match.entity is not None)
        if live.amount is None:
            act.issues.append(Issue("blocker", "ic_amount_unreadable",
                                    f"No commitment amount could be read from the IC log entry for {live.fund}.",
                                    "Recent Investment Activity", sources=[live.sources["Recommendation"]]))
        if not item.funded:
            act.open.append(item)
        if quarter.start <= live.when:
            act.new.append(item)

    largest_first = lambda x: (-(x.amount or 0), x.fund)  # noqa: E731
    act.new.sort(key=largest_first)
    act.open.sort(key=largest_first)
    act.reversals.sort(key=lambda r: (r.reversed.when, r.fund))
    for r in act.reversals:
        if not r.previously_reported:
            act.issues.append(Issue("warning", "ic_reversal_not_in_prior",
                                    f"The approval for {r.fund} {'was withdrawn' if norm(r.reversed.action) == 'withdrawn' else norm(r.reversed.action)} this Quarter but is not named in the prior "
                                    "report; the sentence is still included.", "Recent Investment Activity",
                                    sources=[r.reversed.sources["Committee Action"]]))
    return act
