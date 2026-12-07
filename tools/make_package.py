"""Test tooling, not part of the report generator: write a complete synthetic input package.

The supplied `inputs/` folder is one client and one quarter. This script writes others — a different
client, quarter, number of sleeves, fund list, guideline limits and committee log — in the same file
layout, together with `expected.json`. The expected answers are calculated here from the fixture data
without calling the production portfolio computations. `tests/test_generated.py` runs each package
and compares.

    python tools/make_package.py <scenario> <out-folder>
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from datetime import date, datetime
from pathlib import Path

import openpyxl
from PIL import Image, ImageDraw, ImageFont
from pptx import Presentation
from pptx.util import Inches, Pt
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pmr.contracts import Quarter  # noqa: E402

HOUSE = "Vectera Advisors"
TOTAL = "Vectera Initiated Investments"
SECTORS = ["Apartment", "Office", "Industrial", "Retail", "Hotel", "Other"]
REGIONS = ["Northeast", "Mideast", "East North Central", "West North Central", "Southeast", "Southwest", "Mountain",
           "Pacific", "Various-US", "Ex-US"]
PREFIX = ["Alderwood", "Bramblegate", "Copperfield", "Dunmore", "Eastlake", "Foxhollow", "Granite Peak", "Hawthorne",
          "Ivystone", "Juniper Ridge", "Kingfisher", "Larkspur", "Marlowe", "Northfield", "Oakhaven", "Pinecrest",
          "Quarry Hill", "Rosemont", "Stonebridge", "Thornbury", "Underhill", "Vantage Point", "Westmere", "Yarrow"]
KINDS = {"Strategic": ["Core Property Fund", "Diversified Property Trust", "Industrial Fund", "Multifamily Partners",
                       "Core-Plus Fund", "Logistics Trust", "U.S. Real Estate Fund"],
         "Tactical": ["Value-Add Fund III", "Opportunity Fund V", "Special Situations Fund II", "Distressed Realty Fund IV",
                      "Value-Add Fund VI"],
         "Credit": ["Real Estate Debt Fund II", "Mezzanine Credit Fund III", "Senior Lending Fund IV"]}
PEOPLE = [("Helena Okafor", "Senior Managing Director"), ("Tobias Lindqvist", "Senior Principal"),
          ("Mei-Ling Castellanos", "Principal"), ("Rafael Abernathy", "Senior Analyst")]

SCENARIOS = {
    # three sleeves, limits unlike the sample's, a featured fund with no manager report, a manager NAV that disagrees
    "lakeshore": dict(seed=11, name="Lakeshore Municipal Employees' Pension Fund", code="LMEPF", quarter="2Q26", since=2006,
                      sleeves={"Strategic Investments": 7, "Tactical Investments": 4, "Credit Investments": 3},
                      sector_limit=45, ex_us_limit=20, ltv_limits=[55, 70, 65], range=(6, 14), target=0.09,
                      plan=7.3e9, open=2, reversed=1, industrial=38.0),
    # two sleeves, first quarter of a year (approvals reversed across two log files), a sector over its limit, nothing open
    "harbor": dict(seed=23, name="Harbor County Teachers' Retirement Association", code="HCTRA", quarter="1Q27", since=1998,
                   sleeves={"Strategic Investments": 5, "Tactical Investments": 3},
                   sector_limit=30, ex_us_limit=25, ltv_limits=[45, 60], range=(4, 12), target=0.08,
                   plan=2.1e9, open=0, reversed=2, industrial=33.5),
    # a small book: five funds, so one fund holds several roles; one open approval
    "ridgemont": dict(seed=37, name="Ridgemont Firefighters' Relief and Pension Fund", code="RFRPF", quarter="3Q26", since=2012,
                      sleeves={"Strategic Investments": 3, "Tactical Investments": 2},
                      sector_limit=50, ex_us_limit=30, ltv_limits=[50, 75], range=(5, 15), target=0.12,
                      plan=0.9e9, open=1, reversed=0, industrial=41.0),
    # a liquidated fund still has cash activity; financing columns move and the schedule starts farther down
    "cedar": dict(seed=43, name="Cedar Valley Public Workers Fund", code="CVPWF", quarter="4Q26", since=2003,
                  sleeves={"Strategic Investments": 6, "Tactical Investments": 4},
                  sector_limit=48, ex_us_limit=30, ltv_limits=[55, 70], range=(5, 16), target=0.10,
                  plan=4.2e9, open=1, reversed=1, industrial=35.0, shifted_layout=True),
    # carry forward a still-unfunded approval; a current-quarter approval is already in the flash
    "summit": dict(seed=59, name="Summit County Transit Pension Trust", code="SCTPT", quarter="2Q27", since=2009,
                   sleeves={"Strategic Investments": 5, "Tactical Investments": 4},
                   sector_limit=52, ex_us_limit=65, ltv_limits=[10, 70], range=(7, 18), target=0.11,
                   plan=5.8e9, open=1, reversed=0, industrial=39.0, mixed_approvals=True),
}


def money(x: float) -> float:
    return round(x, 2)


def shares(rng: random.Random, n: int, fixed: dict[int, float] | None = None) -> list[float]:
    """n percentages that sum to exactly 100, with some positions fixed."""
    fixed = fixed or {}
    raw = [rng.uniform(1, 10) for _ in range(n)]
    rest = 100 - sum(fixed.values())
    scale = rest / sum(r for i, r in enumerate(raw) if i not in fixed)
    out = [fixed.get(i, round(r * scale, 4)) for i, r in enumerate(raw)]
    free = next(i for i in range(n) if i not in fixed)
    out[free] = round(out[free] + 100 - sum(out), 6)
    return out


def make_funds(s: dict, rng: random.Random) -> list[dict]:
    names, funds = rng.sample(PREFIX, len(PREFIX)), []
    for sleeve, count in s["sleeves"].items():
        word = sleeve.split()[0]
        for kind in rng.sample(KINDS[word], count):
            core = word == "Strategic"
            commit = rng.choice([15, 20, 25, 30, 40, 50, 60]) * 1e6 * (1 if core else 0.5)
            bmv = money(commit * rng.uniform(0.6, 1.5))
            inc = money(bmv * rng.uniform(0.006, 0.014) * (1 if core else rng.choice([1, -0.3])))
            app = money(bmv * rng.uniform(-0.035, 0.045 if core else 0.09))
            fees = money(bmv * rng.uniform(0.001, 0.004 if core else 0.012))
            contrib, dist = money(rng.choice([0, 0, commit * 0.02])), money(bmv * rng.choice([0, 0.008, 0.012]))
            wd = money(rng.choice([0, 0, 0, bmv * 0.05]))
            f = dict(name=f"{names.pop()} {kind}", sleeve=sleeve, vintage=rng.randint(2009, 2023), commit=commit,
                     funded=money(commit * rng.uniform(0.85, 1.6)), unfunded=0.0 if core else money(commit * rng.uniform(0, 0.2)),
                     returned=money(commit * rng.uniform(0.05, 1.4)), bmv=bmv, contrib=contrib, dist=dist, wd=wd, inc=inc,
                     fees=fees, app=app, emv=money(bmv + contrib - dist - wd + inc - fees + app),
                     ltv=round(rng.uniform(18, 48 if core else 62), 2), ex_us=not core and rng.random() < 0.4,
                     irr=round(rng.uniform(3, 19), 2), mult=round(rng.uniform(1.05, 2.2), 2),
                     periods={p: [round(rng.uniform(-2, 6), 2) for _ in range(4)] for p in ("1", "3", "5")},
                     si=[round(rng.uniform(4, 13), 2), round(rng.uniform(3, 11), 2)],
                     incep=f"{rng.randint(1, 4)}Q {rng.randint(9, 23):02d}")
            funds.append(f)
    funds[-1]["liquidating"] = True  # the last fund is winding down: a market value, but no return history
    if s.get("shifted_layout"):
        fund = funds[-1]
        fund["wd"] = money(fund["wd"] + fund["emv"])
        fund["emv"] = 0.0
    return funds


def quarter_returns(rows: list[dict]) -> list[float]:
    b = sum(r["bmv"] for r in rows)
    inc, app, fees = (sum(r[k] for r in rows) / b * 100 for k in ("inc", "app", "fees"))
    return [inc, app, inc + app, inc + app - fees]


def total_of(rows: list[dict], rng: random.Random) -> dict:
    keys = ("commit", "funded", "unfunded", "returned", "bmv", "contrib", "dist", "wd", "inc", "fees", "app", "emv")
    t = {k: money(sum(r[k] for r in rows)) for k in keys}
    t.update(vintage=min(r["vintage"] for r in rows), ltv=sum(r["ltv"] * r["emv"] for r in rows) / sum(r["emv"] for r in rows),
             periods={p: [round(rng.uniform(-1, 6), 2) for _ in range(4)] for p in ("1", "3", "5")},
             si=[round(rng.uniform(6, 12), 2), round(rng.uniform(5, 10), 2)], incep="1Q 99",
             irr=round(rng.uniform(6, 11), 2), mult=round(rng.uniform(1.2, 1.7), 2))
    return t


def write_flash(path: Path, s: dict, q: Quarter, funds: list[dict], rng: random.Random) -> dict:
    name, portfolio = s["name"], f"{s['name']} Portfolio"
    nav = money(sum(f["emv"] for f in funds))
    sleeves = {sl: [f for f in funds if f["sleeve"] == sl] for sl in s["sleeves"]}
    subs = {sl: total_of(rows, rng) for sl, rows in sleeves.items()}
    total = total_of(funds, rng)
    us, ex = ([f for f in funds if f["ex_us"] is flag] for flag in (False, True))
    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    def funding_row(label, r):
        return [label, r["vintage"], r["commit"], r["funded"], r["unfunded"], r["returned"], r["emv"], r["emv"] / nav * 100]

    def returns_row(label, r, rows):
        if r.get("liquidating"):
            return [label, r["emv"]] + [None] * 18 + [r["incep"], r["irr"], r["mult"]]
        return ([label, r["emv"]] + quarter_returns(rows) + r["periods"]["1"] + r["periods"]["3"] + r["periods"]["5"]
                + r["si"] + [r["incep"], r["irr"], r["mult"]])

    def cash_row(label, r):
        return [label, r["bmv"], r["contrib"] or None, r["dist"], r["wd"], r["inc"], r["fees"], r["app"], r["emv"], r["ltv"]]

    def body(ws, row, with_rows=False):
        for sl, rows in sleeves.items():
            ws.append([sl])
            for f in rows:
                ws.append(row(f["name"], f, [f]) if with_rows else row(f["name"], f))
            ws.append(row(sl, subs[sl], rows) if with_rows else row(sl, subs[sl]))
            ws.append([])
        ws.append(row(TOTAL, total, funds) if with_rows else row(TOTAL, total))
        ws.append([])

    target = round(s["plan"] * s["target"])
    unfunded = total["unfunded"]
    ws = wb.create_sheet("FundingStatus(Agg)")
    for line in ([name], [q.label], ["Portfolio Composition ($)"],
                 ["Total Plan Assets", "Allocation", None, "Market Value", None, "Unfunded Commitments", None, "Remaining Allocation"],
                 [s["plan"], target, s["target"], nav, nav / s["plan"], unfunded, unfunded / s["plan"], money(target - nav - unfunded)],
                 [], ["Performance Summary", "Quarter (%)", None, "1 Year (%)", None, "3 Year (%)", None, "5 Year (%)", None],
                 [None] + ["TGRS", "TNET"] * 4,
                 [portfolio] + quarter_returns(funds)[2:] + [v for p in ("1", "3", "5") for v in total["periods"][p][2:]],
                 [], ["Investment", "Vintage", "Commitment Amount", "Funded Amount", "Unfunded Commitments", "Capital Returned",
                      "Market Value ($)", "Market Value (%)"]):
        ws.append(line)
    body(ws, funding_row)
    ws.append(["Total Current Portfolios"])
    ws.append(funding_row(portfolio, total))
    ws.append([])
    if us:
        ws.append(funding_row("US Portfolio", total_of(us, rng)))
    if ex:
        ws.append(funding_row("Ex-US Portfolio", total_of(ex, rng)))
    else:
        ws.append(["Ex-US Portfolio", None, 0, 0, 0, 0, 0, 0])

    bench = dict(q=round(rng.uniform(0.2, 1.4), 2), y={p: round(rng.uniform(-3, 5), 2) for p in ("1", "3", "5")})
    ws = wb.create_sheet("ReturnsMultiples(Agg)")
    for line in ([None, portfolio], [q.label],
                 ["Investment", "Market Value ($)", "Quarter", None, None, None, "1 Year(s)", None, None, None, "3 Year(s)", None,
                  None, None, "5 Year(s)", None, None, None, "Since Inception", None, "TWR Calculation Inception", "NET IRR",
                  "Net Multiple"],
                 [None, None] + ["INC", "APP", "GRS", "NET"] * 4 + ["GRS", "NET"]):
        ws.append(line)
    body(ws, returns_row, with_rows=True)
    ws.append(["Total Portfolio"])
    ws.append(returns_row(portfolio, total, funds))
    ws.append([f"{s['code']} Custom Benchmark", 0, None, None, None, bench["q"], None, None, None, bench["y"]["1"], None, None, None,
               bench["y"]["3"], None, None, None, bench["y"]["5"], None, 7.5, "1Q 99"])

    ws = wb.create_sheet("CashActivity(Agg)")
    for line in ([None, portfolio], [q.label],
                 ["Investment", "Beginning Market Value ($)", "Contributions", "Distributions", "Withdrawals", "Gross Income",
                  "Manager Fees", "Appreciation", "Market Value ($)", "LTV"]):
        ws.append(line)
    body(ws, cash_row)
    ws.append(cash_row(portfolio, total))

    sector = shares(rng, len(SECTORS), {SECTORS.index("Industrial"): s["industrial"]})
    region = shares(rng, len(REGIONS))
    for title, anchor, heads, vals in (("All Property", "Property Type Diversification (%)", SECTORS, sector),
                                       ("All Geographic", "Geographic Diversification (%)", REGIONS, region)):
        ws = wb.create_sheet(title)
        for line in ([None, portfolio], [q.label], [anchor] + heads, ["Total Portfolio"], [portfolio] + vals):
            ws.append(line)

    ws = wb.create_sheet("AnnReturns(Agg)")
    ws.append([None, portfolio])
    ws.append([q.label])
    ws.append(["Investment"] + [x for n in range(1, 6) for x in (f"{n} Year", None, None, None)])
    ws.append([None] + ["Inc", "App", "Grs", "Net"] * 5)
    years = {n: total["periods"][str(n)] if str(n) in total["periods"] else [round(rng.uniform(-1, 5), 2) for _ in range(4)]
             for n in range(1, 6)}
    by = {n: bench["y"].get(str(n), round(rng.uniform(-3, 4), 2)) for n in range(1, 6)}
    ws.append([f"{s['code']} Custom Benchmark"] + [x for n in range(1, 6) for x in (None, None, None, by[n])])
    ws.append([portfolio] + [x for n in range(1, 6) for x in years[n]])
    if s.get("shifted_layout"):
        wb["FundingStatus(Agg)"].insert_rows(11, amount=8)
        # Swap the cells together with their headers, including all subtotal rows.
        for row in wb["CashActivity(Agg)"].iter_rows(min_row=3, min_col=6, max_col=8):
            row[0].value, row[2].value = row[2].value, row[0].value
    wb.save(path)
    return dict(nav=nav, total=total, subs=subs, sector=sector, bench=bench, target=target,
                qtr=quarter_returns(funds), ex_us_share=sum(f["emv"] for f in ex) / nav * 100)


def write_log(folder: Path, s: dict, q: Quarter, funds: list[dict], rng: random.Random) -> dict:
    head = ["IC #", "Meeting Date", "Committee? (IC, AC, PM)", "Recommendation Category", "Client", "Fund", "Recommendation",
            "Initial Rating", "Presenter", "Committee Action", "Approved Rating"]
    inq = lambda: datetime(q.year, 3 * q.q - rng.randint(0, 2), rng.randint(3, 26))  # noqa: E731
    prev = q.prev()
    before = lambda: datetime(prev.year, 3 * prev.q - rng.randint(0, 2), rng.randint(3, 26))  # noqa: E731
    rows, open_items, reversed_items, carryover, settled = [], [], [], [], []
    add = lambda when, cat, client, fund, text, action: rows.append(  # noqa: E731
        [when, rng.choice(["IC", "PM", "AC"]), cat, client, fund, text, None, "H. Okafor", action, None])
    add(datetime(q.year, 1, 9), "Other", None, None, f"Approve {q.year} committee procedures", "approved")
    for f in funds[:3]:  # earlier approvals for funds that have since closed and are in the flash
        add(before(), "Commitment", s["code"], f["name"], f"Approve a commitment of up to USD{int(f['commit'] / 1e6)} million to {f['name']}",
            "approved")
    for i in range(s["open"]):
        fund, amount = f"{PREFIX[-1 - i]} {['Logistics Partners', 'Value Fund IV'][i]}", [35, 12.5][i]
        when = inq()
        phrase = f"USD{amount:g} million" if i == 0 else f"USD {amount:g} million"
        add(when, "Commitment", s["code"], fund, f"Approve a commitment of up to {phrase} to {fund}", "approved")
        open_items.append(dict(fund=fund, amount=amount * 1e6, month=when.strftime("%B %Y")))
    if s.get("mixed_approvals"):
        fund, amount = "Orchard Terrace Infrastructure Fund", 22.5
        when = before()
        add(when, "Commitment", s["code"], fund, f"Approve a commitment of up to USD {amount:g} million to {fund}", "approved")
        carryover.append(dict(fund=fund, amount=amount * 1e6, month=when.strftime("%B %Y")))
        fund, amount, when = funds[0]["name"], funds[0]["commit"], inq()
        add(when, "Commitment", s["code"], fund, f"Approve a commitment of up to USD {amount / 1e6:g} million to {fund}", "approved")
        settled.append(dict(fund=fund, amount=amount, month=when.strftime("%B %Y")))
    for i in range(s["reversed"]):
        fund, amount, action = f"{PREFIX[-4 - i]} {['Multifamily Fund III', 'Income Fund'][i]}", [25, 30][i], ["withdrawn", "lapsed"][i]
        add(before(), "Commitment", s["code"], fund, f"Approve a commitment of up to USD {amount} million to {fund}", "approved")
        add(inq(), "Commitment", s["code"], fund, f"{'Withdraw' if i == 0 else 'Note the lapse of'} the previously approved "
            f"USD {amount} million commitment to {fund}", action)
        reversed_items.append(fund)
    # rows that must not count: another client, another category, no decision
    add(inq(), "Commitment", "Northwind Pension Trust", "Aspen Core Property Fund", "Approve a commitment of up to USD50 million "
        "to Aspen Core Property Fund", "approved")
    add(inq(), "Due Diligence", s["code"], "Fairmount Net Lease Fund", "Approve Stage 2 due diligence for Fairmount Net Lease Fund",
        "approved")
    add(inq(), "Commitment", s["code"], "Cedar Point Logistics Fund", "Approve a commitment of up to USD20 million to Cedar Point "
        "Logistics Fund", "deferred")
    for year in sorted({r[0].year for r in rows}):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Log"
        ws.append(head)
        for n, r in enumerate(sorted((r for r in rows if r[0].year == year), key=lambda r: r[0])):
            ws.append([7000 + year % 100 * 100 + n] + r)
        wb.save(folder / f"ic_log_{year}.xlsx")
    return dict(open=open_items, reversed=reversed_items, carryover=carryover, settled=settled)


def write_allocation(path: Path, q: Quarter, nav: float, target: float, rng: random.Random) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Allocation History"
    ws.append(["Quarter", "Target Allocation (USD MM)", "Net Asset Value (USD MM)"])
    quarters = [q]
    for _ in range(7):
        quarters.append(quarters[-1].prev())
    for i, x in enumerate(reversed(quarters)):
        back = 7 - i
        ws.append([x.code, round(target / 1e6) - 2 * back, round(nav / 1e6) - back * rng.randint(3, 6) if back else round(nav / 1e6)])
    wb.save(path)


def pdf(path: Path, story: list, header: bool = False) -> None:
    def page(canvas, doc):
        if header:
            canvas.setFont("Helvetica", 8)
            canvas.drawString(54, 760, f"{HOUSE}  |  Trade Secret & Confidential")
            canvas.drawRightString(558, 760, f"Page {doc.page}")
    SimpleDocTemplate(str(path), pagesize=letter, topMargin=60).build(story, onFirstPage=page, onLaterPages=page)


def grid(rows: list[list[str]]) -> Table:
    t = Table(rows, hAlign="LEFT")
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.grey), ("FONTSIZE", (0, 0), (-1, -1), 9)]))
    return t


def write_manager_report(path: Path, f: dict, q: Quarter, rng: random.Random, strategy: bool = False, nav_off: float = 0) -> dict:
    st = getSampleStyleSheet()
    P = lambda text, style="BodyText": Paragraph(text, st[style])  # noqa: E731
    assets = rng.sample(["Gateway Commerce Park (Atlanta)", "Marina Lofts (Tampa)", "Summit Ridge Apartments (Denver)",
                         "Dockside Distribution (Charleston)", "Elm Street Medical Plaza (Nashville)",
                         "Ridgeview Outdoor Storage (Phoenix)", "Northpoint Cold Storage (Columbus)"], 3)
    occupancy = rng.randint(88, 98)
    if strategy:
        story = [P(f["fund"], "Title"), P(f"Fund Overview &amp; Strategy — {q.label}"), P("Fund Strategy", "Heading3"),
                 P(f"{f['fund']} is a closed-end fund targeting the acquisition and repositioning of assets in high-growth "
                   "Sun Belt markets. The strategy focuses on lease-up and mark-to-market of below-market rents."),
                 P("Investment Pipeline", "Heading3"),
                 P(f"The Fund is in its initial deployment period. The near-term pipeline includes {assets[0]} and {assets[1]}. "
                   f"The Manager is targeting a final close of ${rng.randint(4, 9) * 100} million.")]
        facts = dict(assets=assets[:2])
    else:
        net = (f["inc"] - f["fees"] + f["app"]) / f["bmv"] * 100
        direction = "marked up" if f["app"] > 0 else "written down"
        story = [P(f["report_name"], "Title"), P(f"Quarterly Investor Report — {q.label}"),
                 P("Portfolio Manager Commentary", "Heading3"),
                 P(f"The Fund generated a total net return of approximately {net:+.1f}% for the quarter. The Fund's net asset "
                   f"value was approximately ${(f['emv'] + nav_off) / 1e6:.1f} million at quarter-end."),
                 P("Investments Impacting Performance", "Heading3"),
                 P(f"{assets[0]} was {direction} following a reappraisal; occupancy at the asset stood at {occupancy}% at "
                   f"quarter-end. {assets[1]} was held flat pending a planned lease renewal. {assets[2]} completed a "
                   "refinancing during the quarter."),
                 P("Selected Portfolio Statistics (Quarter-End)", "Heading3"),
                 grid([["Metric", "Value"], ["Net Asset Value", f"${f['emv'] + nav_off:,.0f}"],
                       ["Quarter Total Net Return", f"{net:+.2f}%"], ["Loan-to-Value", f"{f['ltv']:.1f}%"]])]
        facts = dict(assets=assets, occupancy=occupancy)
    pdf(path, story + [Spacer(1, 12), P("Confidential — for the exclusive use of Fund investors. SYNTHETIC DOCUMENT FOR TESTING.")])
    return facts


def chart(path: Path, title: str, labels: list[str], values: list[float], show_values: bool) -> None:
    w, h, left, base, top = 900, 520, 90, 440, 80
    img = Image.new("RGB", (w, h), "white")
    d, font, big = ImageDraw.Draw(img), ImageFont.load_default(size=20), ImageFont.load_default(size=26)
    d.text((left, 20), title, fill="black", font=big)
    lo, hi = min(0, int(min(values)) - 1), int(max(values)) + 2
    y = lambda v: base - (v - lo) / (hi - lo) * (base - top)  # noqa: E731
    for tick in range(lo, hi + 1):
        d.line([(left, y(tick)), (w - 40, y(tick))], fill="#dddddd")
        d.text((left - 40, y(tick) - 10), str(tick), fill="black", font=font)
    step = (w - left - 60) / len(values)
    for i, (label, v) in enumerate(zip(labels, values)):
        x = left + 20 + i * step
        d.rectangle([x, min(y(v), y(0)), x + step * 0.6, max(y(v), y(0))], fill="#1f4e79")
        d.text((x, base + 12), label, fill="black", font=font)
        if show_values:
            d.text((x + 4, min(y(v), y(0)) - 26), f"{v:.1f}%", fill="black", font=font)
    d.line([(left, y(0)), (w - 40, y(0))], fill="black", width=2)
    img.save(path)


def write_deck(path: Path, q: Quarter, rng: random.Random, tmp: Path) -> list[dict]:
    prs = Presentation()
    blank = prs.slide_layouts[6]

    def slide(title: str, text: str = "", image: Path | None = None):
        sl = prs.slides.add_slide(blank)
        box = sl.shapes.add_textbox(Inches(0.5), Inches(0.3), Inches(9), Inches(0.8))
        box.text_frame.text = title
        box.text_frame.paragraphs[0].font.size = Pt(26)
        if text:
            body = sl.shapes.add_textbox(Inches(0.5), Inches(1.1), Inches(9), Inches(1.2))
            body.text_frame.word_wrap = True
            body.text_frame.text = text
        if image:
            sl.shapes.add_picture(str(image), Inches(1), Inches(2.4), width=Inches(8))

    years = [str(q.year - 4 + i) for i in range(5)]
    charts = [dict(title="U.S. Private Real Estate Fund Returns (net, %)", labels=["Quarter", "1-Year", "3-Year"],
                   values=[round(rng.uniform(0.4, 1.6), 1), round(rng.uniform(2, 5), 1), round(rng.uniform(-4, -1), 1)], shown=True),
              dict(title="Forecast Annual NOI Growth by Sector (%)", labels=["Resid.", "Indust.", "Retail", "Office"],
                   values=[round(rng.uniform(3, 5), 1), round(rng.uniform(2.5, 4.5), 1), round(rng.uniform(1, 2.5), 1),
                           round(rng.uniform(0.2, 1.2), 1)], shown=True),
              dict(title="U.S. Industrial Vacancy Rate (%)", labels=years, values=[round(rng.uniform(3, 8), 1) for _ in years],
                   shown=False)]
    slide(f"Market Outlook — {q.label}\n{HOUSE} — House View")
    slide("Key Themes", "•  Private real estate values have stabilized and income is again the main driver of return.\n"
          "•  We favor residential and necessity retail, are neutral on industrial as new supply is absorbed, and remain "
          "underweight office.\n•  Leverage discipline matters: refinancing costs remain above in-place coupons.")
    texts = ["Trailing three-year returns still carry the repricing, while the latest quarter and one-year figures are positive.",
             "Residential leads forecast income growth; office lags across the forecast horizon.",
             "Industrial vacancy rose as a record delivery wave arrived and is expected to ease as starts fall."]
    for n, (c, text) in enumerate(zip(charts, texts)):
        png = tmp / f"chart{n}.png"
        chart(png, c["title"], c["labels"], c["values"], c["shown"])
        slide(["Return Backdrop — U.S. Private Real Estate", "Sector Outlook — Forecast NOI Growth",
               "Industrial — Neutral"][n], text, png)
    slide("Office — Underweight", "•  Only best-in-class, well-located assets are favored.\n•  Leasing is improving off a low "
          "base, but the recovery is uneven.")
    slide("Positioning Summary", "•  Maintain moderate loan-to-value.\n•  Tilt toward residential and necessity retail; "
          "underweight office.\n•  Deploy patiently as pricing stabilizes.")
    prs.save(path)
    return charts


def write_prior(path: Path, s: dict, q: Quarter, sleeve_titles: list[str]) -> None:
    st, code, name = getSampleStyleSheet(), s["code"], s["name"]
    P = lambda text, style="BodyText": Paragraph(text, st[style])  # noqa: E731
    words = [sl.split()[0].lower() for sl in s["sleeves"]]
    contents = ["Portfolio Overview", "Investment Guidelines & Fund Statistics", "Portfolio Managers",
                "Annualized Time-Weighted Return", "Performance Update", *sleeve_titles, "Recent Investment Activity",
                "Market Update", "Allocation Over Time", "Diversification", "Compliance", "Disclosure Statements",
                "Appendix A: Quarterly Flash Report"]
    story = [Spacer(1, 200), P(name, "Title"), P("Performance Measurement Report", "Title"), P(q.label, "Title"),
             P(f"Prepared by {HOUSE}"), PageBreak(), P("Contents", "Heading2"),
             *[P(f"{i}. {t.replace('&', '&amp;')}") for i, t in enumerate(contents, 1)], PageBreak(),
             P("Portfolio Overview", "Heading2"),
             P(f'{name} ("{code}") retained {HOUSE} ("Vectera") as investment manager to invest and manage its real estate '
               f'portfolio ("Portfolio" or "Program") in {s["since"]}. Vectera was awarded discretion over the Program beginning '
               f'in {s["since"] + 6}. Since inception, approximately $0.50 billion has been committed or approved for commitment.'),
             P(f"{code} has allocated {s['target'] * 100:.1f}% of total plan assets to real estate, with an allowable range of "
               f"{s['range'][0]}–{s['range'][1]}%. The Portfolio seeks long-term net nominal returns in excess of the {code} "
               "Custom Benchmark (NCREIF ODCE, net of fees), and is diversified across property type, geography and strategy."),
             P("Portfolio Managers", "Heading2"),
             *[P(f"{who}, {title}  •  {who.replace(' ', '.')}@vectera.com") for who, title in PEOPLE], PageBreak(),
             P("Compliance", "Heading2"),
             grid([["Guideline", "Limit", "Actual", "Status"],
                   ["Style / sector concentration", f"<={s['sector_limit']}% per sector", "30.0% (Industrial)", "In compliance"],
                   ["Location diversification", f"<={s['ex_us_limit']}% Ex-US", "5.0% Ex-US", "In compliance"],
                   ["Leverage (loan-to-value)", "<=" + " / ".join(f"{x}%" for x in s["ltv_limits"]),
                    " / ".join(f"30.0% {w}" for w in words), "In compliance"],
                   ["Return objective", "Exceed benchmark", "4.00% vs 3.00% (1-Yr)", "In compliance"]]),
             Spacer(1, 12), P("Disclosure Statements", "Heading2"),
             P(f"This Performance Measurement Report has been prepared by {HOUSE} solely for {name} and is intended for the "
               f"exclusive and confidential use of {code} and its authorized representatives. Past performance is not indicative "
               "of future results. All figures in this report are synthetic and were created solely for testing.")]
    pdf(path, story, header=True)


def rank(n: int) -> str:
    return ["Largest", "Second-largest"][n]


def build(scenario: str, out: Path) -> dict:
    s = SCENARIOS[scenario]
    rng, q = random.Random(s["seed"]), Quarter.parse(s["quarter"])
    out.mkdir(parents=True, exist_ok=True)
    (out / "manager_reports").mkdir(exist_ok=True)
    funds = make_funds(s, rng)
    flash = write_flash(out / f"flash_{q.code}.xlsx", s, q, funds, rng)
    log = write_log(out, s, q, funds, rng)
    write_allocation(out / "allocation_history.xlsx", q, flash["nav"], flash["target"], rng)
    titles = ["Tactical and Special Situations Portfolio" if sl.startswith("Tactical") else f"{sl.split()[0]} Portfolio"
              for sl in s["sleeves"]]
    write_prior(out / f"prior_pmr_{q.prev().code}.pdf", s, q.prev(), titles)
    charts = write_deck(out / f"market_outlook_{q.code}.pptx", q, rng, out)
    for png in out.glob("chart*.png"):
        png.unlink()

    # ---- the answers, from the generated numbers
    for f in funds:
        f["contribution"] = f["inc"] - f["fees"] + f["app"]
    by_c = sorted(funds, key=lambda f: -f["contribution"])
    roles: dict[str, list[str]] = {}
    for n, f in enumerate([f for f in by_c if f["contribution"] > 0][:2]):
        roles.setdefault(f["name"], []).append(f"{rank(n)} contributor")
    for n, f in enumerate([f for f in reversed(by_c) if f["contribution"] < 0][:2]):
        roles.setdefault(f["name"], []).append(f"{rank(n)} detractor")
    for n, f in enumerate(sorted(funds, key=lambda f: -f["emv"])[:2]):
        roles.setdefault(f["name"], []).append(f"{rank(n)} individual position")
    featured = [f for f in funds if f["name"] in roles]

    reports, skipped = {}, featured[-1]["name"]  # one featured fund's manager sends nothing
    for i, f in enumerate(featured):
        if f["name"] == skipped:
            continue
        f["report_name"] = f["name"].replace("Fund III", "Fund 3, L.P.").replace("Value-Add", "Value Add") if i == 0 else f["name"]
        stem = f["report_name"].lower().replace(" ", "_").replace(",", "").replace(".", "")
        reports[f["name"]] = write_manager_report(out / "manager_reports" / f"{stem}_{q.code}.pdf", f, q, rng,
                                                  nav_off=250_000 if i == 1 else 0)
    bystander = next(f for f in funds if f["name"] not in roles)  # a report existing is not a reason to feature a fund
    bystander["report_name"] = bystander["name"]
    write_manager_report(out / "manager_reports" / f"bystander_{q.code}.pdf", bystander, q, rng)
    for item in log["open"]:
        write_manager_report(out / "manager_reports" / f"{item['fund'].lower().replace(' ', '_')}_{q.code}.pdf",
                             dict(fund=item["fund"]), q, rng, strategy=True)

    top = max(range(len(SECTORS)), key=lambda i: flash["sector"][i])
    port_1y, total = flash["total"]["periods"]["1"][3], flash["total"]
    outstanding = log["open"] + log["carryover"]
    expected = dict(
        client=s["name"], code=s["code"], quarter=q.code, nav=flash["nav"], funds=len(funds),
        roles={k: v for k, v in roles.items()}, contributions={f["name"]: money(f["contribution"]) for f in featured},
        open=log["open"], reversed=log["reversed"], carryover=log["carryover"], settled=log["settled"],
        committed_or_approved=total["commit"] + sum(o["amount"] for o in outstanding),
        zero_nav=[f["name"] for f in funds if f["emv"] == 0], positions=len(funds) + len(outstanding),
        qtr_gross=flash["qtr"][2], qtr_net=flash["qtr"][3],
        irr=total["irr"], multiple=total["mult"], no_report=skipped, bystander=bystander["name"],
        nav_disagrees=featured[1]["name"] if len(featured) > 1 and featured[1]["name"] != skipped else None,
        compliance=dict(
            sector=dict(actual=flash["sector"][top], name=SECTORS[top], ok=flash["sector"][top] <= s["sector_limit"]),
            ex_us=dict(actual=flash["ex_us_share"], ok=flash["ex_us_share"] <= s["ex_us_limit"]),
            ltv=dict(actual=[flash["subs"][sl]["ltv"] for sl in s["sleeves"]],
                     ok=all(flash["subs"][sl]["ltv"] <= lim for sl, lim in zip(s["sleeves"], s["ltv_limits"]))),
            ret=dict(actual=[port_1y, flash["bench"]["y"]["1"]], ok=port_1y > flash["bench"]["y"]["1"])),
        range=list(s["range"]), sleeve_titles=titles, charts=charts, report_facts=reports)
    (out / "expected.json").write_text(json.dumps(expected, indent=1), encoding="utf-8")
    return expected


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("scenario", choices=SCENARIOS)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    e = build(args.scenario, args.output)
    print(f"{e['client']} {e['quarter']}: {e['funds']} funds, NAV ${e['nav']:,.0f} -> {args.output}")
