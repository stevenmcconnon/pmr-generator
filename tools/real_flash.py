"""Test tooling, not part of the report generator: rebuild a flash workbook from a published report.

Public pension boards post their consultant's quarterly real estate Performance Measurement Report.
Those reports end with a "Performance Flash Report": the same tables as the flash workbook, printed.
This script reads those pages and writes them out in the workbook layout, so the generator can be run
on a real portfolio. The figures and fund names are the report's own; only the layout is rebuilt.

What is not in the printed pages and is therefore made here, each noted where it happens:
  * the allocation in dollars (printed only as a percentage of plan assets);
  * the sheet called AnnReturns, filled from the trailing-period columns of the returns pages;
  * the row labels the workbook contract fixes (the total row and the client's portfolio row).
Printed returns are rounded to one decimal, so footing checks on percentages can miss by rounding.

    python tools/real_flash.py <report.pdf> <out.xlsx>
    python tools/real_flash.py --report-only <board-packet.pdf> <out.pdf>   # to use one as a prior report
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import openpyxl
import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pmr import contracts as c  # noqa: E402

ROW_GAP, COL_GAP, FOOTER_Y = 5.5, 9.0, 570
FUNDING = ["Vintage", "Commitment Amount", "Funded Amount", "Unfunded Commitments", "Capital Returned",
           "Market Value ($)", "Market Value (%)", "Market Value + Unfunded Commitments (%)"]
CASH = ["Beginning Market Value ($)", "Contributions", "Distributions", "Withdrawals", "Gross Income",
        "Manager Fees", "Appreciation", "Market Value ($)", "LTV"]
SUBS = {"INC": "INC", "APP": "APP", "TGRS": "GRS", "TNET": "NET"}
SINGLE = {"twr": "TWR Calculation Inception", "net": "NET IRR", "equity": "Net Multiple"}


def cells(page) -> list[tuple[float, float, float, str]]:
    """(left, right, vertical centre, text) of every text line, as the page looks when upright."""
    out = []
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            text = "".join(s["text"] for s in line["spans"]).strip()
            r = pymupdf.Rect(line["bbox"]) * page.rotation_matrix
            if text and (r.y0 + r.y1) / 2 < FOOTER_Y:
                out.append((r.x0, r.x1, (r.y0 + r.y1) / 2, text))
    return out


def rows_of(items: list) -> list[list]:
    rows: list[list] = []
    for item in sorted(items, key=lambda i: i[2]):
        if rows and item[2] - rows[-1][0][2] <= ROW_GAP:
            rows[-1].append(item)
        else:
            rows.append([item])
    return [sorted(r) for r in rows]


def value(text: str):
    """A printed cell as a number, a period label such as '1Q 25', or None for N/A and dashes."""
    t = re.sub(r"[€£¥$,%\s]", "", text)
    if re.fullmatch(r"-?\d+(\.\d+)?", t):
        return float(t) if "." in t else int(t)
    return text if re.fullmatch(r"[1-4]Q ?\d\d", text) else None


def is_value(text: str) -> bool:
    return value(text) is not None or text in ("N/A", "-")


def clean(label: str) -> str:
    return re.sub(r"(?<=[A-Za-z.)])\d$", "", label).strip()  # a footnote mark printed against the name


def table(page, below: float = 0, above: float = FOOTER_Y) -> tuple[list[tuple[str, list]], list[float], list[list]]:
    """The table on a page: (label, values by column) per row, the column positions, and the header cells."""
    rows = [r for r in rows_of(cells(page)) if below < r[0][2] < above]
    lefts = [round(r[0][0]) for r in rows if not is_value(r[0][3])]
    label_x = max(set(lefts), key=lefts.count)
    body = [r for r in rows if abs(r[0][0] - label_x) <= 2 and not re.match(r"\d( |$)", r[0][3])]
    first_y = body[0][0][2]
    edges = sorted(x1 for r in body for (_, x1, _, t) in r if is_value(t))
    cols: list[float] = []
    for x in edges:
        if not cols or x - cols[-1] > COL_GAP:
            cols.append(x)
        else:
            cols[-1] = x
    out = []
    for r in body:
        vals = [None] * len(cols)
        for (_, x1, _, t) in r:
            if is_value(t):
                vals[min(range(len(cols)), key=lambda i: abs(cols[i] - x1))] = value(t)
        label = " ".join(t for (_, _, _, t) in r if not is_value(t))
        out.append((clean(label), vals if any(is_value(t) for *_, t in r) else []))
    header = [r for r in rows if first_y - 32 < r[0][2] < first_y]
    return out, cols, header


def header_labels(header: list[list], cols: list[float]) -> list[str]:
    """Column titles from the header cells above each column, joined top to bottom."""
    names = [""] * len(cols)
    for r in header:
        for (x0, x1, _, t) in r:
            i = min(range(len(cols)), key=lambda k: abs(cols[k] - (x0 + x1) / 2))
            if abs(cols[i] - (x0 + x1) / 2) < 25:
                names[i] = f"{names[i]} {t}".strip()
    return names


def returns_keys(header: list[list], cols: list[float]) -> list[tuple[str, str | None]]:
    """(group, sub-column) for each returns column: 'Quarter'/'INC', ..., then the single columns."""
    subs = sorted((x0, t) for r in header for (x0, _, _, t) in r if t in SUBS)
    top = min(y for r in header for (_, _, y, t) in r if re.fullmatch(r"Quarter|\d+ Year", t))
    groups = sorted((x0, t) for r in header for (x0, _, y, t) in r
                    if re.fullmatch(r"Quarter|Fiscal Year \d+|\d+ Year|Inception", t) and abs(y - top) < 3)
    keys: list[tuple[str, str | None]] = [("Market Value ($)", None)]
    for i, (_, sub) in enumerate(subs):
        g = groups[i // 4][1]
        g = "Since Inception" if g == "Inception" else re.sub(r"^(\d+ Year)$", r"\1(s)", g)
        keys.append((g, SUBS[sub]))
    words = {t.split()[0].lower() for r in header for *_, t in r}
    keys += [(SINGLE[w], None) for w in ("twr", "net", "equity") if w in words]
    if len(keys) != len(cols):
        raise SystemExit(f"returns page: {len(cols)} columns found, {len(keys)} titles read")
    return keys


def merge(target: dict, rows: list, keys: list) -> None:
    for label, vals in rows:  # a sleeve's heading and its subtotal share a label: keep them apart
        target.setdefault((label, bool(vals)), {}).update({k: v for k, v in zip(keys, vals) if v is not None})


def build(pdf: Path, out: Path) -> None:
    doc = pymupdf.open(pdf)
    text = [p.get_text() for p in doc]
    start = next(i for i, t in enumerate(text) if "Portfolio Composition ($)" in t)
    pages = lambda title: [doc[i] for i in range(start, len(doc)) if title in text[i]]  # noqa: E731
    front = " ".join(text[start - 15:start])
    name = re.search(r"([A-Z][\w’' ]+Retirement System)", front).group(1).replace("’", "'")
    quarter = c.Quarter.in_text(front)

    # --- composition, performance summary and funding status
    first = cells(doc[start])
    y_of = lambda label: next(y for (_, _, y, t) in first if t.startswith(label))  # noqa: E731
    strip = [r for r in rows_of(first) if y_of("Total Plan Assets") < r[0][2] < y_of("Performance Summary")]
    plan = next(value(t) for r in strip for *_, t in r if value(t) and value(t) > 1e9)
    total = [value(t) for *_, t in next(r for r in strip if r[0][3] == "Total")[1:]]
    share, nav, nav_share, unfunded, unfunded_share, remaining = total[:6]
    summary, _, _ = table(doc[start], below=y_of("Performance Summary"), above=y_of("Funding Status ($)") - 15)
    funding: dict = {}
    for i, p in enumerate(pages("Funding Status ($)")):
        merge(funding, table(p, below=y_of("Funding Status ($)") if i == 0 else 0)[0], FUNDING)

    returns: dict = {}
    for p in pages("Returns (%)"):
        rows, cols, header = table(p)
        if any("Local Currency" in label for label, _ in rows):
            rows = rows[next(i for i, (label, _) in enumerate(rows) if label == "Indices") + 1:]
        if any(t in SUBS for r in header for *_, t in r) and any(t == "INC" for r in header for *_, t in r):
            merge(returns, rows, returns_keys(header, cols))
    cash: dict = {}
    for p in pages("Quarterly Cash Flow Activity ($)"):
        merge(cash, table(p)[0], CASH)
    spread, titles = {}, {}
    for title in ("Property Type Diversification (%)", "Geographic Diversification (%)"):
        spread[title] = {}
        for p in pages(title):
            rows, cols, header = table(p)
            titles[title] = header_labels(header, cols)
            merge(spread[title], rows, titles[title])

    # --- write the workbook in the contract's layout
    total_label = next(k for k, has in reversed(funding) if has)  # the last row with values is the portfolio total
    portfolio = f"{name} Portfolio"
    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    def sheet(title: str, data: dict, keys: list, anchor: str = "Investment", head: list = ()) -> None:
        ws = wb.create_sheet(title)
        for line in head or ([None, portfolio], [quarter.label]):
            ws.append(line)
        groups = [k[0] if isinstance(k, tuple) else k for k in keys]
        ws.append([anchor] + [g if i == 0 or g != groups[i - 1] else None for i, g in enumerate(groups)])
        if any(isinstance(k, tuple) and k[1] for k in keys):
            ws.append([None] + [k[1] if isinstance(k, tuple) else None for k in keys])
        for (label, has), vals in data.items():
            if label == total_label and has:  # the contract's two names for the portfolio total
                ws.append([c.TOTAL_ROW] + [vals.get(k) for k in keys])
                label = portfolio
            ws.append([label] + [vals.get(k) for k in keys])

    head = [[name], [quarter.label], ["Portfolio Composition ($)"],
            ["Total Plan Assets", "Allocation", None, "Market Value", None, "Unfunded Commitments", None, "Remaining Allocation"],
            # the allocation in dollars is not printed: plan assets × the printed target share
            [plan, round(plan * share / 100), share / 100, nav, nav_share / 100, unfunded, unfunded_share / 100, remaining],
            [], ["Performance Summary", "Quarter (%)", None, "1 Year (%)", None, "3 Year (%)", None, "5 Year (%)", None],
            [None] + ["TGRS", "TNET"] * 4]
    head += [[portfolio if label == "Private Real Estate Portfolio" else label] + vals for label, vals in summary if vals]
    sheet(c.SHEET_FUNDING, funding, FUNDING, head=head + [[]])

    rkeys = list(dict.fromkeys(k for vals in returns.values() for k in vals))
    order = ["Market Value ($)", "Quarter", "Fiscal", "1 Year(s)", "3 Year(s)", "5 Year(s)", "10 Year(s)", "Since Inception",
             "TWR Calculation Inception", "NET IRR", "Net Multiple"]
    rkeys.sort(key=lambda k: (next(i for i, o in enumerate(order) if k[0].startswith(o)), list(SUBS.values()).index(k[1]) if k[1] else 0))
    sheet(c.SHEET_RETURNS, returns, rkeys)
    sheet(c.SHEET_CASH, cash, CASH)
    for title, name_ in (("Property Type Diversification (%)", c.SHEET_PROPERTY), ("Geographic Diversification (%)", c.SHEET_GEO)):
        sheet(name_, spread[title], titles[title], anchor=title)
    # AnnReturns is not printed as a page: the trailing-period returns of the portfolio and the benchmarks
    ann_keys = [(f"{n} Year", s) for n in (1, 3, 5, 10) for s in ("Inc", "App", "Grs", "Net")]
    ann = {(label, has): {(f"{k[0].split()[0]} Year", k[1].title()): v for k, v in vals.items() if k[0].endswith("Year(s)")}
           for (label, has), vals in returns.items()
           if has and (label == total_label or "ODCE" in label or "benchmark" in label.lower())}
    sheet(c.SHEET_ANN, ann, ann_keys)
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)
    print(f"{name}, {quarter.label}: {sum(1 for v in cash.values() if v)} cash rows, {len(rkeys)} return columns -> {out}")


def report_only(pdf: Path, out: Path) -> None:
    """Copy a board packet without the board's cover memo, so it starts at the consultant's own title page."""
    doc = pymupdf.open(pdf)
    first = next(i for i, p in enumerate(doc) if "Table of Contents" in p.get_text()) - 1
    doc.select(range(first, len(doc)))
    doc.save(out)


if __name__ == "__main__":
    if sys.argv[1] == "--report-only":
        report_only(Path(sys.argv[2]), Path(sys.argv[3]))
    else:
        build(Path(sys.argv[1]), Path(sys.argv[2]))
