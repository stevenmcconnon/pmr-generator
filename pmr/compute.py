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


def num_at(row: Row | None, key: str) -> Num:
    f = row.fig(key) if row else None
    ok = f is not None and isinstance(f.value, (int, float)) and not isinstance(f.value, bool)
    return Num(float(f.value), [f.source]) if ok else Num(None)


def derive(formula: str, fn, *parts: Num) -> Num:
    """Derive a value from other values; None if any input is missing."""
    srcs = [s for p in parts for s in p.sources]
    if any(p.value is None for p in parts):
        return Num(None, srcs, formula)
    return Num(fn(*(p.value for p in parts)), srcs, formula)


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
    income, fees, app = (num_at(f.cash, k) for k in ("Gross Income", "Manager Fees", "Appreciation"))
    # A blank cell among the three counts as zero; the roll-forward check proves the row still foots.
    # All three blank means the fund had no quarter to attribute.
    parts = [n if n.value is not None else Num(0.0) for n in (income, fees, app)]
    contribution = Num(None) if all(n.value is None for n in (income, fees, app)) else derive(
        "Gross Income − Manager Fees + Appreciation", lambda i, m, a: i - m + a, *parts)
    return FundFacts(f.name, f.sleeve, num_at(f.funding, "Market Value ($)"), num_at(f.funding, "Market Value (%)"),
                     num_at(f.returns, "Quarter|NET"), income, fees, app, contribution, num_at(f.cash, "LTV"))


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
    additive = {
        c.SHEET_FUNDING: ["Commitment Amount", "Funded Amount", "Unfunded Commitments", "Capital Returned",
                          "Market Value ($)", "Market Value (%)"],
        c.SHEET_CASH: ["Beginning Market Value ($)", "Contributions", "Distributions", "Withdrawals", "Gross Income",
                       "Manager Fees", "Appreciation", "Market Value ($)"],
        c.SHEET_RETURNS: ["Market Value ($)"],
    }
    # A truly blank cash movement can represent no activity, including when
    # a subtotal is zero. The roll-forward and additive checks still require it to foot.
    blank_cash_flows = {"Contributions", "Distributions", "Withdrawals", "Gross Income", "Manager Fees", "Appreciation"}
    for table in (flash.funding, flash.cash, flash.returns):
        keys = additive[table.sheet]
        missing_headers = [key for key in keys if norm(key) not in {norm(k) for k in table.keys}]
        if missing_headers:
            out.append(Check(f"{table.sheet}: required headers", False, ", ".join(missing_headers)))
            continue
        total = table.other(c.TOTAL_ROW)
        if total is None:
            out.append(Check(f"{table.sheet}: portfolio total", False, f"missing {c.TOTAL_ROW}"))
        rows = [f for s in table.sleeves for f in s.funds + [s.subtotal]] + ([total] if total else [])
        allowed = blank_cash_flows if table is flash.cash else set()
        invalid = False
        for row in rows:
            for key in keys:
                if row.num(key) is None and (key not in allowed or row.fig(key) is not None):
                    out.append(Check(f"{table.sheet}: {row.label}, {key}", False, "missing or non-numeric value"))
                    invalid = True
        if invalid or total is None:
            continue
        if table is flash.cash:
            for row in rows:
                diff = (val(row, "Beginning Market Value ($)") + val(row, "Contributions") - val(row, "Distributions")
                        - val(row, "Withdrawals") + val(row, "Gross Income") - val(row, "Manager Fees")
                        + val(row, "Appreciation") - val(row, "Market Value ($)"))
                add(f"Roll-forward: {row.label}", diff, 0.02)
        for key in keys:
            tol = 0.006 if "%" in key else 0.02
            for s in table.sleeves:
                add(f"{table.sheet}: {key}, funds sum to {s.name}",
                    sum(val(f, key) for f in s.funds) - val(s.subtotal, key), tol * max(len(s.funds), 1))
            add(f"{table.sheet}: {key}, sleeves sum to {c.TOTAL_ROW}",
                sum(val(s.subtotal, key) for s in table.sleeves) - val(total, key), tol * max(len(table.sleeves), 1))
    for f in flash.funds():
        for other in (f.returns, f.cash):
            if other is None or other.num("Market Value ($)") is None or f.funding.num("Market Value ($)") is None:
                out.append(Check(f"{f.name} has a market value on every sheet", False, "missing or blank on a sheet"))
            else:
                add(f"Market value agrees across sheets: {f.name} ({other.fig('Market Value ($)').source.sheet})",
                    val(f.funding, "Market Value ($)") - val(other, "Market Value ($)"), 0.01)
    for table, name in ((flash.by_property, "Property types"), (flash.by_region, "Regions")):
        row = flash.portfolio_row(table) if table else None
        if not row or any(row.num(k) is None for k in table.keys):
            out.append(Check(f"{name} exposure", False, "missing portfolio row or non-numeric exposure"))
        else:
            add(f"{name} sum to 100%", sum(row.num(k) for k in table.keys) - 100, 0.05)
    return out


def _compliance(flash: Flash, prior: Prior | None, sleeves: list[SleeveFacts], bench_1y: Num, port_1y: Num,
                issues: list[Issue]) -> tuple[list[ComplianceRow], Num, Num]:
    row = flash.portfolio_row(flash.by_property) if flash.by_property else None
    sectors = [(k, num_at(row, k)) for k in (row.cells if row else {})]
    sectors = [(k, n) for k, n in sectors if n.value is not None]
    top = max(sectors, key=lambda kn: kn[1].value, default=(None, Num(None)))
    sector = Num(top[1].value, top[1].sources, None, top[0])
    ex_us = num_at(flash.funding.other(c.EX_US_ROW), "Market Value (%)")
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
        sleeves.append(SleeveFacts(s.name, num_at(s.subtotal, "Market Value (%)"),
                                   num_at(sub_r.subtotal if sub_r else None, "Quarter|NET"),
                                   num_at(sub_c.subtotal if sub_c else None, "LTV"),
                                   [f for f in funds if f.sleeve == s.name]))

    total_f, total_r, total_c = (t.other(c.TOTAL_ROW) for t in (flash.funding, flash.returns, flash.cash))
    comp = lambda key: Num(float(flash.composition[key].value), [flash.composition[key].source]) \
        if key in flash.composition else Num(None)  # noqa: E731
    bench_r, bench_a = flash.benchmark_row(flash.returns), flash.benchmark_row(flash.ann) if flash.ann else None
    port_a = flash.portfolio_row(flash.ann) if flash.ann else None
    nav, plan, target = num_at(total_f, "Market Value ($)"), comp("Total Plan Assets"), comp("Allocation")
    open_items = activity.open if activity else []
    open_amount = Num(sum(x.amount or 0 for x in open_items), [x.approved.sources["Recommendation"] for x in open_items],
                      "sum of open approvals in the IC log")
    funded = num_at(total_f, "Commitment Amount")
    nums = {
        "nav": nav, "plan_assets": plan, "target": target, "target_share": comp("Allocation share"),
        "funded_committed": funded, "open_amount": open_amount,
        "committed_or_approved": derive("flash committed total + open approvals", lambda a, b: a + b, funded, open_amount),
        "n_funded": Num(float(len(funds)), [f.mv.sources[0] for f in funds if f.mv.sources], "count of funds in the flash"),
        "n_open": Num(float(len(open_items)), open_amount.sources or (activity.examined if activity else []),
                      "count of open approvals in the IC log"),
        "nav_pct_plan": derive("NAV ÷ total plan assets × 100", lambda a, b: a / b * 100, nav, plan),
        "nav_pct_target": derive("NAV ÷ target allocation × 100", lambda a, b: a / b * 100, nav, target),
        "irr": num_at(total_r, "NET IRR"), "multiple": num_at(total_r, "Net Multiple"),
        "qtr_net": num_at(flash.summary, "Quarter (%)|TNET"), "qtr_gross": num_at(flash.summary, "Quarter (%)|TGRS"),
        "yr_net": num_at(flash.summary, "1 Year (%)|TNET"),
        "bench_qtr": num_at(bench_r, "Quarter|NET"), "bench_yr": num_at(bench_a, "1 Year|Net"),
        "income": num_at(total_c, "Gross Income"), "appreciation": num_at(total_c, "Appreciation"),
        "begin_nav": num_at(total_c, "Beginning Market Value ($)"),
        "ltv_total": num_at(total_c, "LTV"),
        "us": num_at(flash.funding.other(c.US_ROW), "Market Value (%)"),
    }
    # With no open approval the count cites the fund rows alone, so its sources are exactly the positions counted.
    nums["n_positions"] = derive("funded investments + open approvals", lambda a, b: a + b, nums["n_funded"],
                               nums["n_open"] if open_items else Num(0.0))

    compliance, sector, ex_us = _compliance(flash, prior, sleeves, nums["bench_yr"], nums["yr_net"], issues)
    nums["top_sector"], nums["ex_us_fund_level"] = sector, ex_us
    prop_row = flash.portfolio_row(flash.by_property) if flash.by_property else None
    geo_row = flash.portfolio_row(flash.by_region) if flash.by_region else None
    nums["ex_us_look_through"] = num_at(geo_row, "Ex-US")

    twr = [(n, num_at(port_a, f"{n} Year|Net"), num_at(bench_a, f"{n} Year|Net")) for n in horizons]
    twr = [t for t in twr if t[1].value is not None and t[2].value is not None]
    if absent := [f"{n}-year" for n in horizons if n not in [t[0] for t in twr]]:
        issues.append(Issue("warning", "twr_horizon_missing", f"The flash has no {' or '.join(absent)} net return for both the "
                            "Portfolio and the benchmark, so the Annualized Time-Weighted Return exhibit leaves it out.",
                            "Annualized Time-Weighted Return"))

    allocation: list[tuple[str, Num, Num]] = []
    # History is commonly rounded to whole millions, so a closing figure "differs" beyond half a million.
    differs = lambda mine, flash_num: flash_num.value is None or abs(mine.value - flash_num.value) > 500_000  # noqa: E731
    reaching = [s for s in allocations if s and s[-1][0] == quarter.code]
    matched_allocations = [s for s in reaching if not differs(s[-1][1], target) and not differs(s[-1][2], nav)]
    distinct = {tuple((q, t.value, n.value) for q, t, n in s): s for s in reaching}
    if matched_allocations:
        signatures = {tuple((q, t.value, n.value) for q, t, n in series) for series in matched_allocations}
        if len(signatures) == 1:
            allocation = matched_allocations[0]
        else:
            sources = [s[-1][2].sources[0] for s in matched_allocations]
            issues.append(Issue("warning", "allocation_ambiguous", "Multiple allocation histories match the closing "
                                "NAV and target but disagree on earlier figures. The exhibit is omitted.",
                                "Allocation Over Time", needs_ack=True, sources=sources))
    elif len(distinct) == 1:
        # One history, and it disagrees with the flash. The matching rule exists to choose between competing files; with
        # nothing to choose between, a disagreement is flagged for a named confirmation, not settled by dropping the exhibit.
        allocation = reaching[0]
        last = allocation[-1]
        gaps = [f"{what} of ${mine.value / 1e6:,.1f}M where the flash has ${flash_num.value / 1e6:,.1f}M"
                for what, mine, flash_num in (("target allocation", last[1], target), ("net asset value", last[2], nav))
                if flash_num.value is not None and differs(mine, flash_num)]
        issues.append(Issue("warning", "allocation_mismatch", f"The allocation history gives a {quarter.code} "
                            f"{' and a '.join(gaps) or 'closing figure the flash does not report'}. The exhibit is drawn from "
                            "the history as supplied and says so; confirm which source is right.", "Allocation Over Time",
                            needs_ack=True, sources=[*last[1].sources, *target.sources, *last[2].sources, *nav.sources]))
    elif allocations:
        issues.append(Issue("warning", "allocation_mismatch", "No allocation history series matches the reporting quarter, "
                            "closing NAV and target allocation. The exhibit is omitted.", "Allocation Over Time"))

    # §1.12: the prior report is the comparison baseline. A history that restates what was printed last quarter is flagged.
    was = prior.allocation if prior else {}
    restated = [(q, t, n) for q, t, n in allocation
                if q in was and (abs(t.value / 1e6 - was[q][0]) > 0.5 or abs(n.value / 1e6 - was[q][1]) > 0.5)]
    if restated:
        q, t, n = restated[-1]
        issues.append(Issue("warning", "allocation_restated", f"The allocation history differs from the prior report for "
                            f"{len(restated)} earlier quarter(s). For {q} it gives a target of ${t.value / 1e6:,.0f}M and a NAV "
                            f"of ${n.value / 1e6:,.0f}M; the prior report printed ${was[q][0]:,.0f}M and ${was[q][1]:,.0f}M. "
                            "The report says so; confirm the restatement.", "Allocation Over Time", needs_ack=True,
                            sources=[*t.sources, Source(prior.file)]))

    checks = _checks(flash)
    for chk in checks:
        if not chk.ok:
            issues.append(Issue("blocker", "footing", f"Footing check failed — {chk.name}: {chk.detail}."))
    return Facts(quarter, funds, sleeves, pos, neg, held, len([f for f in funds if (f.contribution.value or 0) < 0]),
                 nums, twr,
                 [(k, n) for k in (prop_row.cells if prop_row else {}) if (n := num_at(prop_row, k)).value is not None],
                 [(k, n) for k in (geo_row.cells if geo_row else {}) if (n := num_at(geo_row, k)).value is not None],
                 allocation, compliance, bench_r.label if bench_r else (bench_a.label if bench_a else None),
                 activity, checks, issues)
