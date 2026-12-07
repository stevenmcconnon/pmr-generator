"""All computing, ranking, reconciling and compliance checking. Deterministic code only (SPEC §1.16).

Every result is a Num: the value, the input cells it came from and, when derived, the formula.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import openpyxl

from . import contracts as c
from .contracts import Issue, Quarter, Row, Source, norm
from .flash import Flash, Fund
from .ic_log import Activity
from .prior_report import Prior


@dataclass
class Num:
    value: float | None
    sources: list[Source] = field(default_factory=list)
    formula: str | None = None
    label: str | None = None  # a name carried with the value, e.g. the sector for a concentration figure

    @property
    def kind(self) -> str:
        return "computed" if self.formula else "flash"


def of(row: Row | None, key: str) -> Num:
    f = row.fig(key) if row else None
    ok = f is not None and isinstance(f.value, (int, float)) and not isinstance(f.value, bool)
    return Num(float(f.value), [f.source]) if ok else Num(None)


def calc(formula: str, fn, *parts: Num) -> Num:
    """Derive a value from other values; None if any input is missing."""
    srcs = [s for p in parts for s in p.sources]
    if any(p.value is None for p in parts):
        return Num(None, srcs, formula)
    return Num(fn(*(p.value for p in parts)), srcs, formula)


def _zero_if_blank(n: Num) -> Num:
    return n if n.value is not None else Num(0.0, n.sources)


@dataclass
class FundFacts:
    name: str
    sleeve: str
    mv: Num
    mv_pct: Num
    net_qtr: Num
    income: Num
    fees: Num
    appreciation: Num
    contribution: Num
    ltv: Num
    roles: list[str] = field(default_factory=list)


@dataclass
class SleeveFacts:
    name: str
    mv_pct: Num
    net_qtr: Num
    ltv: Num
    funds: list[FundFacts]


@dataclass
class ComplianceRow:
    name: str
    limit_text: str
    actual: list[Num]  # the figure(s) tested
    limit_sources: list[Source]
    status: str  # In compliance | Out of compliance | Not assessed
    kind: str


@dataclass
class Check:
    name: str
    ok: bool
    detail: str


@dataclass
class Facts:
    quarter: Quarter
    funds: list[FundFacts]
    sleeves: list[SleeveFacts]
    contributors: list[FundFacts]
    detractors: list[FundFacts]
    positions: list[FundFacts]
    n_negative: int
    nums: dict[str, Num]
    twr: list[tuple[int, Num, Num]]  # (years, portfolio, benchmark)
    property_mix: list[tuple[str, Num]]
    region_mix: list[tuple[str, Num]]
    allocation: list[tuple[str, Num, Num]]  # (quarter code, target $MM, NAV $MM)
    compliance: list[ComplianceRow]
    benchmark_label: str | None
    activity: Activity | None
    checks: list[Check] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)


def _fund_facts(f: Fund) -> FundFacts:
    income, fees, app = (of(f.cash, k) for k in ("Gross Income", "Manager Fees", "Appreciation"))
    if all(x.value is None for x in (income, fees, app)):
        contribution = Num(None)
    else:
        contribution = calc("Gross Income − Manager Fees + Appreciation", lambda i, m, a: i - m + a,
                            *map(_zero_if_blank, (income, fees, app)))
    return FundFacts(f.name, f.sleeve, of(f.funding, "Market Value ($)"), of(f.funding, "Market Value (%)"),
                     of(f.returns, "Quarter|NET"), income, fees, app, contribution, of(f.cash, "LTV"))


def select(funds: list[FundFacts], n: int) -> tuple[list[FundFacts], list[FundFacts], list[FundFacts], list[Issue]]:
    """Rank by dollars (SPEC §1.3–§1.5): n largest contributors, n largest detractors, n largest positions."""
    ranked = [f for f in funds if f.contribution.value is not None]
    pos = sorted((f for f in ranked if f.contribution.value > 0), key=lambda f: (-f.contribution.value, f.name))
    neg = sorted((f for f in ranked if f.contribution.value < 0), key=lambda f: (f.contribution.value, f.name))
    held = sorted((f for f in funds if (f.mv.value or 0) > 0), key=lambda f: (-f.mv.value, f.name))
    issues = []
    for label, group, key in (("contributor", pos, lambda f: f.contribution.value),
                              ("detractor", neg, lambda f: f.contribution.value),
                              ("individual position", held, lambda f: f.mv.value)):
        for i, f in enumerate(group[:n]):
            f.roles.append(f"{c.RANKS[i]} {label}")
        if len(group) > n and key(group[n - 1]) == key(group[n]):
            issues.append(Issue("warning", "ranking_tie", f"{group[n - 1].name} and {group[n].name} tie as "
                                f"{c.RANKS[n - 1]} {label}; the tie was broken alphabetically.", "Performance Update"))
    return pos[:n], neg[:n], held[:n], issues


def _checks(flash: Flash) -> list[Check]:
    """Footing (SPEC §1.8): roll-forward per fund, funds to sleeves, sleeves to total, and sheet to sheet."""
    out = []
    add = lambda name, diff, tol: out.append(Check(name, abs(diff) <= tol, f"difference {diff:,.4f}"))  # noqa: E731
    val = lambda row, key: row.num(key) or 0.0  # noqa: E731
    cash_rows = [(f.label, f) for s in flash.cash.sleeves for f in s.funds + [s.subtotal]]
    total = flash.cash.other(c.TOTAL_ROW)
    for label, row in cash_rows + ([(c.TOTAL_ROW, total)] if total else []):
        diff = (val(row, "Beginning Market Value ($)") + val(row, "Contributions") - val(row, "Distributions")
                - val(row, "Withdrawals") + val(row, "Gross Income") - val(row, "Manager Fees")
                + val(row, "Appreciation") - val(row, "Market Value ($)"))
        add(f"Roll-forward: {label}", diff, 0.02)
    additive = {
        c.SHEET_FUNDING: ["Commitment Amount", "Funded Amount", "Unfunded Commitments", "Capital Returned",
                          "Market Value ($)", "Market Value (%)"],
        c.SHEET_CASH: ["Beginning Market Value ($)", "Contributions", "Distributions", "Withdrawals", "Gross Income",
                       "Manager Fees", "Appreciation", "Market Value ($)"],
        c.SHEET_RETURNS: ["Market Value ($)"],
    }
    for table in (flash.funding, flash.cash, flash.returns):
        for key in additive[table.sheet]:
            tol = 0.006 if "%" in key else 0.02
            for s in table.sleeves:
                add(f"{table.sheet}: {key}, funds sum to {s.name}",
                    sum(val(f, key) for f in s.funds) - val(s.subtotal, key), tol * max(len(s.funds), 1))
            if (tot := table.other(c.TOTAL_ROW)) is not None:
                add(f"{table.sheet}: {key}, sleeves sum to {c.TOTAL_ROW}",
                    sum(val(s.subtotal, key) for s in table.sleeves) - val(tot, key), tol * max(len(table.sleeves), 1))
    for f in flash.funds():
        for other in (f.returns, f.cash):
            if other is None or other.num("Market Value ($)") is None or f.funding.num("Market Value ($)") is None:
                out.append(Check(f"{f.name} has a market value on every sheet", False, "missing or blank on a sheet"))
            else:
                add(f"Market value agrees across sheets: {f.name} ({other.fig('Market Value ($)').source.sheet})",
                    val(f.funding, "Market Value ($)") - val(other, "Market Value ($)"), 0.01)
    for table, name in ((flash.by_property, "Property types"), (flash.by_region, "Regions")):
        row = flash.portfolio_row(table) if table else None
        if row:
            add(f"{name} sum to 100%", sum(v.value for v in row.cells.values() if isinstance(v.value, (int, float))) - 100, 0.05)
    return out


def _compliance(flash: Flash, prior: Prior | None, sleeves: list[SleeveFacts], bench_1y: Num, port_1y: Num,
                issues: list[Issue]) -> tuple[list[ComplianceRow], Num, Num]:
    row = flash.portfolio_row(flash.by_property) if flash.by_property else None
    sectors = [(k, of(row, k)) for k in (row.cells if row else {})]
    sectors = [(k, n) for k, n in sectors if n.value is not None]
    top = max(sectors, key=lambda kn: kn[1].value, default=(None, Num(None)))
    sector = Num(top[1].value, top[1].sources, None, top[0])
    ex_us = of(flash.funding.other(c.EX_US_ROW), "Market Value (%)")
    rows: list[ComplianceRow] = []
    status = lambda ok: "In compliance" if ok else "Out of compliance"  # noqa: E731
    for g in (prior.guidelines if prior else []):
        actual: list[Num] = []
        result = "Not assessed"
        if g.kind == "sector" and g.limits and sector.value is not None:
            actual, result = [sector], status(sector.value <= g.limits[0])
        elif g.kind == "ex_us" and g.limits and ex_us.value is not None:
            actual, result = [ex_us], status(ex_us.value <= g.limits[0])
        elif g.kind == "ltv" and g.limits:
            by_word = dict(zip(g.sleeve_order, g.limits))
            oks = []
            for i, s in enumerate(sleeves):
                word = norm(s.name).split()[0]
                limit = by_word.get(word)
                if limit is None and not by_word and i < len(g.limits):
                    limit = g.limits[i]  # the prior report does not name the sleeves: assume its order, and say so
                    issues.append(Issue("warning", "ltv_limit_assumed", f"The prior report does not say which leverage limit "
                                        f"applies to which sleeve; {g.limits[i]:g}% was applied to {s.name} by position. "
                                        "Confirm.", "Compliance", needs_ack=True, sources=[g.source]))
                if limit is None or s.ltv.value is None:
                    issues.append(Issue("blocker", "ltv_limit_unmapped", f"No leverage limit could be matched to the "
                                        f"{s.name} sleeve from the prior report.", "Compliance", sources=[g.source]))
                    continue
                actual.append(Num(s.ltv.value, s.ltv.sources, None, word))
                oks.append(s.ltv.value <= limit)
            if oks and len(oks) == len(sleeves):
                result = status(all(oks))
        elif g.kind == "return" and port_1y.value is not None and bench_1y.value is not None:
            actual, result = [port_1y, bench_1y], status(port_1y.value > bench_1y.value)
        rows.append(ComplianceRow(g.name, g.limit_text, actual, [g.source], result, g.kind))
        if result == "Out of compliance":  # true, and printed; but nobody should learn of a breach from the client
            issues.append(Issue("warning", f"compliance_breach_{g.kind}", f"'{g.name}' is out of compliance with its limit "
                                f"({g.limit_text}). Confirm that the report should go out showing the breach.", "Compliance",
                                needs_ack=True, sources=[g.source]))
        if result == "Not assessed":
            issues.append(Issue("blocker", f"compliance_not_assessed_{g.kind}",
                                f"Compliance check '{g.name}' could not be completed from the inputs.", "Compliance"))
    return rows, sector, ex_us


def load_allocation(path: Path, rel: str, quarter: Quarter) -> list[tuple[str, Num, Num]]:
    """Target allocation and NAV per quarter, in dollars, up to and including the reporting quarter."""
    wb = openpyxl.load_workbook(path, data_only=True)
    for ws in wb.worksheets:
        for head in ws.iter_rows(max_row=5):
            cols = {norm(x.value): x for x in head if isinstance(x.value, str)}
            q = next((x for k, x in cols.items() if k == "quarter"), None)
            t = next((x for k, x in cols.items() if "target allocation" in k), None)
            n = next((x for k, x in cols.items() if "net asset value" in k), None)
            if None in (q, t, n):
                continue
            out = []
            for row in ws.iter_rows(min_row=head[0].row + 1):
                try:
                    when = Quarter.parse(str(row[q.column - 1].value))
                except ValueError:
                    continue
                if not all(isinstance(row[h.column - 1].value, (int, float)) for h in (t, n)):
                    continue  # a blank quarter is left out of the exhibit
                if (when.year, when.q) <= (quarter.year, quarter.q):
                    def num(header) -> Num:  # the header says the unit, e.g. "(USD MM)"
                        x = row[header.column - 1]
                        mm = "mm" in norm(header.value).split()
                        return Num(float(x.value) * (1e6 if mm else 1.0), [Source(rel, ws.title, x.coordinate)],
                                   "cell value × 1,000,000 (the column header states $MM)" if mm else None)
                    out.append(((when.year, when.q), when.code, num(t), num(n)))
            return [x[1:] for x in sorted(out, key=lambda x: x[0])]
    return []


def compute(flash: Flash, prior: Prior | None, activity: Activity | None, allocations: list[list[tuple[str, Num, Num]]],
            quarter: Quarter, featured_n: int, horizons: list[int]) -> Facts:
    issues: list[Issue] = list(flash.issues)
    funds = [_fund_facts(f) for f in flash.funds()]
    for f in funds:
        if f.contribution.value is None:
            issues.append(Issue("warning", "no_cash_activity", f"{f.name} has no income, fee or appreciation figures "
                                "in the flash and is left out of the contributor/detractor ranking.", "Performance Update"))
    pos, neg, held, tie_issues = select(funds, featured_n)
    issues += tie_issues

    sleeves = []
    for s in flash.funding.sleeves:
        sub_r, sub_c = flash.sleeve(flash.returns, s.name), flash.sleeve(flash.cash, s.name)
        sleeves.append(SleeveFacts(s.name, of(s.subtotal, "Market Value (%)"),
                                   of(sub_r.subtotal if sub_r else None, "Quarter|NET"),
                                   of(sub_c.subtotal if sub_c else None, "LTV"),
                                   [f for f in funds if f.sleeve == s.name]))

    total_f, total_r, total_c = (t.other(c.TOTAL_ROW) for t in (flash.funding, flash.returns, flash.cash))
    comp = lambda key: Num(float(flash.composition[key].value), [flash.composition[key].source]) \
        if key in flash.composition else Num(None)  # noqa: E731
    bench_r, bench_a = flash.benchmark_row(flash.returns), flash.benchmark_row(flash.ann) if flash.ann else None
    port_a = flash.portfolio_row(flash.ann) if flash.ann else None
    nav, plan, target = of(total_f, "Market Value ($)"), comp("Total Plan Assets"), comp("Allocation")
    open_items = activity.open if activity else []
    open_amount = Num(sum(x.amount or 0 for x in open_items), [x.approved.sources["Recommendation"] for x in open_items],
                      "sum of open approvals in the IC log")
    funded = of(total_f, "Commitment Amount")
    nums = {
        "nav": nav, "plan_assets": plan, "target": target, "target_share": comp("Allocation share"),
        "funded_committed": funded, "open_amount": open_amount,
        "committed_or_approved": calc("flash committed total + open approvals", lambda a, b: a + b, funded, open_amount),
        "n_funded": Num(float(len(funds)), [f.mv.sources[0] for f in funds if f.mv.sources], "count of funds in the flash"),
        "n_open": Num(float(len(open_items)), open_amount.sources or (activity.examined if activity else []),
                      "count of open approvals in the IC log"),
        "nav_pct_plan": calc("NAV ÷ total plan assets × 100", lambda a, b: a / b * 100, nav, plan),
        "nav_pct_target": calc("NAV ÷ target allocation × 100", lambda a, b: a / b * 100, nav, target),
        "irr": of(total_r, "NET IRR"), "multiple": of(total_r, "Net Multiple"),
        "qtr_net": of(flash.summary, "Quarter (%)|TNET"), "qtr_gross": of(flash.summary, "Quarter (%)|TGRS"),
        "yr_net": of(flash.summary, "1 Year (%)|TNET"),
        "bench_qtr": of(bench_r, "Quarter|NET"), "bench_yr": of(bench_a, "1 Year|Net"),
        "income": of(total_c, "Gross Income"), "appreciation": of(total_c, "Appreciation"),
        "begin_nav": of(total_c, "Beginning Market Value ($)"),
        "ltv_total": of(total_c, "LTV"),
        "us": of(flash.funding.other(c.US_ROW), "Market Value (%)"),
    }
    nums["n_positions"] = calc("funded investments + open approvals", lambda a, b: a + b, nums["n_funded"], nums["n_open"])

    compliance, sector, ex_us = _compliance(flash, prior, sleeves, nums["bench_yr"], nums["yr_net"], issues)
    nums["top_sector"], nums["ex_us_fund_level"] = sector, ex_us
    prop_row = flash.portfolio_row(flash.by_property) if flash.by_property else None
    geo_row = flash.portfolio_row(flash.by_region) if flash.by_region else None
    nums["ex_us_look_through"] = of(geo_row, "Ex-US")

    twr = [(n, of(port_a, f"{n} Year|Net"), of(bench_a, f"{n} Year|Net")) for n in horizons]
    twr = [t for t in twr if t[1].value is not None and t[2].value is not None]

    allocation: list[tuple[str, Num, Num]] = []
    for series in allocations:
        last = series[-1] if series else None
        if last and last[0] == quarter.code and nav.value and abs(last[2].value - nav.value) <= 1e6:
            allocation = series
    if allocations and not allocation:
        issues.append(Issue("warning", "allocation_mismatch", "No allocation history series ends at this Quarter with a "
                            "NAV matching the flash; the Allocation Over Time exhibit is omitted.", "Allocation Over Time"))

    checks = _checks(flash)
    for chk in checks:
        if not chk.ok:
            issues.append(Issue("blocker", "footing", f"Footing check failed — {chk.name}: {chk.detail}."))
    return Facts(quarter, funds, sleeves, pos, neg, held, len([f for f in funds if (f.contribution.value or 0) < 0]),
                 nums, twr,
                 [(k, n) for k in (prop_row.cells if prop_row else {}) if (n := of(prop_row, k)).value is not None],
                 [(k, n) for k in (geo_row.cells if geo_row else {}) if (n := of(geo_row, k)).value is not None],
                 allocation, compliance, bench_r.label if bench_r else (bench_a.label if bench_a else None),
                 activity, checks, issues)
