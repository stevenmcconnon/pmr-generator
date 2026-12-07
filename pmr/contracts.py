"""Shared types and the input contract. Every stage imports from here.

The label constants below are the file/tab/column contract SPEC §1.18 says stays the same between
periods. Nothing client- or quarter-specific belongs in this file.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

# ---- input contract: sheet names and labels (SPEC §1.3, §1.9) ----
SHEET_FUNDING = "FundingStatus(Agg)"
SHEET_RETURNS = "ReturnsMultiples(Agg)"
SHEET_CASH = "CashActivity(Agg)"
SHEET_PROPERTY = "All Property"
SHEET_GEO = "All Geographic"
SHEET_ANN = "AnnReturns(Agg)"
FLASH_SHEETS = (SHEET_FUNDING, SHEET_RETURNS, SHEET_CASH, SHEET_PROPERTY, SHEET_GEO, SHEET_ANN)

TOTAL_ROW = "Vectera Initiated Investments"  # the two sleeves roll up into this row (SPEC §1.2)
EX_US_ROW = "Ex-US Portfolio"
US_ROW = "US Portfolio"

IC_COLUMNS = ("Meeting Date", "Recommendation Category", "Client", "Fund", "Recommendation", "Committee Action")
IC_COMMITMENT = "commitment"
IC_APPROVED = "approved"
IC_REVERSALS = ("withdrawn", "lapsed")
IC_NO_DECISION = ("deferred",)

ORDINALS = ("First", "Second", "Third", "Fourth")
RANKS = ("largest", "second-largest", "third-largest", "fourth-largest")


def norm(text: object) -> str:
    """Case-, spacing- and punctuation-insensitive form used to compare labels."""
    return re.sub(r"[^a-z0-9]+", " ", str(text).casefold()).strip()


@dataclass(frozen=True)
class Quarter:
    q: int
    year: int

    @classmethod
    def parse(cls, text: str) -> Quarter:
        m = re.fullmatch(r"\s*([1-4])Q(\d{2}|\d{4})\s*", text, re.I)
        if not m:
            raise ValueError(f"Quarter must look like 4Q25, got {text!r}")
        year = int(m.group(2))
        return cls(int(m.group(1)), year + 2000 if year < 100 else year)

    @property
    def code(self) -> str:
        return f"{self.q}Q{self.year % 100:02d}"

    @property
    def label(self) -> str:
        return f"{ORDINALS[self.q - 1]} Quarter {self.year}"

    @property
    def start(self) -> date:
        return date(self.year, 3 * self.q - 2, 1)

    @property
    def end(self) -> date:
        nxt = self.next()
        return date.fromordinal(nxt.start.toordinal() - 1)

    def next(self) -> Quarter:
        return Quarter(1, self.year + 1) if self.q == 4 else Quarter(self.q + 1, self.year)

    def prev(self) -> Quarter:
        return Quarter(4, self.year - 1) if self.q == 1 else Quarter(self.q - 1, self.year)

    @classmethod
    def in_text(cls, text: str) -> Quarter | None:
        """Find a 'Fourth Quarter 2025' style label in free text."""
        m = re.search(rf"({'|'.join(ORDINALS)}) Quarter (\d{{4}})", text or "", re.I)
        return cls(ORDINALS.index(m.group(1).title()) + 1, int(m.group(2))) if m else None


@dataclass(frozen=True)
class Source:
    """Where one value or passage came from. `file` is relative to the inputs folder."""

    file: str
    sheet: str | None = None
    cell: str | None = None
    page: int | None = None
    slide: int | None = None
    note: str | None = None

    def locator(self) -> str:
        parts = [self.file]
        if self.sheet:
            parts.append(f"{self.sheet}!{self.cell}" if self.cell else self.sheet)
        if self.page:
            parts.append(f"p.{self.page}")
        if self.slide:
            parts.append(f"slide {self.slide}")
        if self.note:
            parts.append(self.note)
        return " · ".join(parts)


@dataclass(frozen=True)
class Fig:
    """One value read from an input by code, with its locator."""

    value: object
    source: Source


@dataclass
class Row:
    label: str
    cells: dict[str, Fig]
    row: int

    def fig(self, key: str) -> Fig | None:
        if key in self.cells:
            return self.cells[key]
        want = norm(key)
        return next((f for k, f in self.cells.items() if norm(k) == want), None)

    def num(self, key: str) -> float | None:
        f = self.fig(key)
        return float(f.value) if f and isinstance(f.value, (int, float)) and not isinstance(f.value, bool) else None


@dataclass
class Sleeve:
    name: str
    funds: list[Row]
    subtotal: Row


@dataclass
class Table:
    sheet: str
    keys: list[str]
    sleeves: list[Sleeve] = field(default_factory=list)
    others: dict[str, Row] = field(default_factory=dict)
    blank_rows: list[str] = field(default_factory=list)  # labelled rows inside a sleeve with no values

    def other(self, label: str) -> Row | None:
        want = norm(label)
        return next((r for k, r in self.others.items() if norm(k) == want), None)

    def starting(self, prefix: str) -> Row | None:
        want = norm(prefix)
        return next((r for k, r in self.others.items() if norm(k).startswith(want)), None)

    def fund(self, name: str) -> Row | None:
        want = norm(name)
        return next((f for s in self.sleeves for f in s.funds if norm(f.label) == want), None)


@dataclass
class Issue:
    """Something the reviewer must see. A blocker stops finalization; a warning does not (SPEC §1.15)."""

    level: str  # "warning" | "blocker"
    code: str
    message: str
    section: str | None = None
    needs_ack: bool = False  # warning that a human must confirm before finalization (chart readings)
    sources: list[Source] = field(default_factory=list)


@dataclass
class Claim:
    """One line of the traceability manifest (SPEC §1.17)."""

    id: str
    section: str
    kind: str  # flash | computed | ic_log | prior_report | chart | manager_report | deck | template
    text: str
    value: object = None
    sources: list[Source] = field(default_factory=list)
    formula: str | None = None
    verified: bool | None = None  # True once a check has tied the printed figure back to its source
    display: str = ""  # the figure or passage exactly as printed
    page: int | None = None  # page of the output PDF it appears on
