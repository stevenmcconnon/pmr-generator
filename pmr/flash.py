"""Read the quarterly flash workbook by sheet name and header label, never by cell position.

Every value keeps the sheet and cell it was read from. Layout is discovered from labels:
a header row is found by its first-column label, a sleeve is a heading row whose label
reappears lower down as a subtotal row, and funds are the rows in between.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import openpyxl

from . import contracts as c
from .contracts import Fig, Issue, Quarter, Row, Sleeve, Source, Table, norm


@dataclass
class Fund:
    name: str
    sleeve: str
    funding: Row
    returns: Row | None
    cash: Row | None


@dataclass
class Flash:
    file: str
    client_name: str
    quarter: Quarter | None
    composition: dict[str, Fig] = field(default_factory=dict)
    summary: Row | None = None  # the client's row under "Performance Summary"
    funding: Table | None = None
    returns: Table | None = None
    cash: Table | None = None
    by_property: Table | None = None
    by_region: Table | None = None
    ann: Table | None = None
    issues: list[Issue] = field(default_factory=list)

    @property
    def has_data(self) -> bool:
        return bool(self.funding and self.funding.sleeves and self.cash and self.returns)

    def funds(self) -> list[Fund]:
        out = []
        for s in self.funding.sleeves:
            for row in s.funds:
                out.append(Fund(row.label, s.name, row, self.returns.fund(row.label), self.cash.fund(row.label)))
        return out

    def sleeve(self, table: Table, name: str) -> Sleeve | None:
        return next((s for s in table.sleeves if norm(s.name) == norm(name)), None)

    def portfolio_row(self, table: Table) -> Row | None:
        """The row labelled with the client's name (the portfolio-total row on that sheet)."""
        return table.starting(self.client_name)

    def benchmark_row(self, table: Table) -> Row | None:
        return next((r for k, r in table.others.items() if "benchmark" in norm(k).split()), None)


def _sheet(wb, name: str):
    return next((ws for ws in wb.worksheets if norm(ws.title) == norm(name)), None)


def _find_row(ws, label: str) -> int | None:
    want = norm(label)
    for (cell,) in ws.iter_rows(min_col=1, max_col=1):
        if isinstance(cell.value, str) and norm(cell.value) == want:
            return cell.row
    return None


def _header(ws, r: int) -> tuple[dict[int, str], int]:
    """Column keys for the header at row r. A second header row (INC/APP/GRS/NET under 'Quarter')
    gives keys like 'Quarter|NET'; the group label is carried right until the next one."""
    top = {x.column: str(x.value).strip() for x in ws[r] if x.column > 1 and x.value is not None}
    below = ws[r + 1] if r < ws.max_row else ()
    vals = [x for x in below if x.column > 1 and x.value is not None]
    is_sub = bool(vals) and below[0].value is None and all(isinstance(x.value, str) for x in vals)
    sub = {x.column: x.value.strip() for x in vals} if is_sub else {}
    keys, group = {}, None
    for col in sorted(set(top) | set(sub)):
        group = top.get(col, group)
        keys[col] = f"{group}|{sub[col]}" if col in sub else top[col]
    return keys, r + (2 if sub else 1)


def read_block(ws, file: str, anchor: str, stop: str | None = None) -> Table | None:
    """Read the table whose header row starts with `anchor`, down to `stop` or the end of the sheet."""
    r = _find_row(ws, anchor)
    if r is None:
        return None
    keys, first = _header(ws, r)
    rows: list[Row] = []
    for cells in ws.iter_rows(min_row=first):
        label = cells[0].value
        if not isinstance(label, str) or not label.strip():
            continue
        if stop and norm(label) == norm(stop):
            break
        vals = {keys[x.column]: Fig(x.value, Source(file, ws.title, x.coordinate))
                for x in cells[1:] if x.value is not None and x.column in keys}
        rows.append(Row(label.strip(), vals, cells[0].row))

    table, used = Table(ws.title, list(keys.values())), set()
    for i, head in enumerate(rows):
        if head.cells or i in used:
            continue
        j = next((k for k in range(i + 1, len(rows)) if rows[k].cells and norm(rows[k].label) == norm(head.label)), None)
        if j is None:
            continue  # a heading with no matching subtotal row, e.g. "Total Portfolio"
        table.sleeves.append(Sleeve(head.label, [x for x in rows[i + 1:j] if x.cells], rows[j]))
        table.blank_rows += [x.label for x in rows[i + 1:j] if not x.cells]
        used |= set(range(i, j + 1))
    table.others = {x.label: x for k, x in enumerate(rows) if k not in used and x.cells}
    return table


def _composition(ws, file: str) -> dict[str, Fig]:
    """The 'Total Plan Assets' strip: a value under each label, and a share in the unlabelled column after it."""
    r = _find_row(ws, "Total Plan Assets")
    if r is None:
        return {}
    out, labels = {}, {x.column: str(x.value).strip() for x in ws[r] if x.value is not None}
    for x in ws[r + 1]:
        if x.value is None:
            continue
        src = Source(file, ws.title, x.coordinate)
        if x.column in labels:
            out[labels[x.column]] = Fig(x.value, src)
        elif x.column - 1 in labels:
            out[labels[x.column - 1] + " share"] = Fig(x.value, src)
    return out


def peek(path: Path) -> tuple[str, Quarter | None, bool] | None:
    """Cheap check used by discovery: (client name, quarter, has data) if this workbook is a flash."""
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        ws = _sheet(wb, c.SHEET_FUNDING)
        if ws is None:
            return None
        head = [v for row in ws.iter_rows(max_row=3, values_only=True) for v in row if isinstance(v, str)]
        quarter = next((q for q in map(Quarter.in_text, head) if q), None)
        # the fund table starts wherever the summary above it ends, so look down the whole first column
        has_data = any(isinstance(v, str) and norm(v) == "investment" for (v,) in ws.iter_rows(max_col=1, values_only=True))
        return _client_name(head), quarter, has_data
    finally:
        wb.close()


def _client_name(strings: list[str]) -> str:
    first = next((s.strip() for s in strings if s.strip() and not Quarter.in_text(s)), "")
    return first.removesuffix(" Portfolio").strip()


def load(path: Path, rel: str) -> Flash:
    wb = openpyxl.load_workbook(path, data_only=True)
    sheets = {name: _sheet(wb, name) for name in c.FLASH_SHEETS}
    fs = sheets[c.SHEET_FUNDING]
    top = [x.value for row in fs.iter_rows(max_row=3) for x in row if isinstance(x.value, str)] if fs else []
    flash = Flash(rel, _client_name(top), next((q for q in map(Quarter.in_text, top) if q), None))
    for name, ws in sheets.items():
        if ws is None:
            flash.issues.append(Issue("blocker", "flash_sheet_missing", f"Sheet '{name}' is not in {rel}."))
    if fs:
        flash.composition = _composition(fs, rel)
        perf = read_block(fs, rel, "Performance Summary", stop="Investment")
        flash.summary = perf.starting(flash.client_name) if perf else None
        flash.funding = read_block(fs, rel, "Investment")
    for attr, name, anchor in (("returns", c.SHEET_RETURNS, "Investment"), ("cash", c.SHEET_CASH, "Investment"),
                               ("ann", c.SHEET_ANN, "Investment"),
                               ("by_property", c.SHEET_PROPERTY, "Property Type Diversification (%)"),
                               ("by_region", c.SHEET_GEO, "Geographic Diversification (%)")):
        if sheets[name] is not None:
            setattr(flash, attr, read_block(sheets[name], rel, anchor))
    for t in (flash.funding, flash.returns, flash.cash):
        for label in (t.blank_rows if t else []):
            flash.issues.append(Issue("warning", "flash_blank_row",
                                      f"'{label}' is listed on sheet '{t.sheet}' with no values and was skipped."))
    return flash
