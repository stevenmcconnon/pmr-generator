"""Build the draft report as plain data: sections of blocks, plus one manifest claim per printed figure.

Everything here is deterministic. Sentences that carry figures are templates filled by code; the
only blocks a model writes are the `slot` blocks, which start empty and are filled by narrative.py.
A figure appears in text as {{claim-id|display}} so the PDF and the review page can both find it.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import contracts as c
from . import fmt
from .compute import Facts, FundFacts, Num
from .contracts import Claim, Fig, Source, norm
from .entities import canonical
from .discover import Inputs
from .flash import Flash
from .prior_report import Prior

MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")
NUMBER_WORDS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
MARKER = re.compile(r"\{\{(c\d+)\|(.*?)\}\}")


def load_template() -> dict:
    return tomllib.loads((Path(__file__).parent / "template.toml").read_text(encoding="utf-8"))


@dataclass
class Block:
    kind: str  # h2 | p | line | lead | note | table | chart
    text: str = ""
    rows: list[list[str]] | None = None
    data: dict = field(default_factory=dict)
    origin: str = "data"  # data | prior | template | ai
    slot: dict | None = None  # set on blocks a model writes: {"type": ..., "subject": ...}
    status: str = "ok"  # ok | pending | unavailable | withheld | rejected
    id: str = ""


@dataclass
class Section:
    key: str
    title: str
    level: int = 1
    page: bool = False
    blocks: list[Block] = field(default_factory=list)


@dataclass
class Draft:
    client_name: str
    client_code: str
    quarter_code: str
    quarter_label: str
    firm: dict
    sections: list[Section] = field(default_factory=list)
    claims: list[Claim] = field(default_factory=list)
    missing: list[tuple[str, str]] = field(default_factory=list)  # figures printed as "n/a"

    def blocks(self):
        return (b for s in self.sections for b in s.blocks)

    def to_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, d: dict) -> Draft:
        d = dict(d)
        d["sections"] = [Section(**{**s, "blocks": [Block(**b) for b in s["blocks"]]}) for s in d["sections"]]
        d["claims"] = [Claim(**{**x, "sources": [Source(**s) for s in x["sources"]]}) for x in d["claims"]]
        return cls(**d)


def mark(claim_id: str, shown: str) -> str:
    """How a claimed figure or sentence is embedded in block text; MARKER reads it back."""
    return f"{{{{{claim_id}|{shown}}}}}"


def plain_text(text: str) -> str:
    """Block text as a reader sees it: markers and bold tags removed."""
    return re.sub(r"</?b>", "", MARKER.sub(r"\2", text))


class Ledger:
    """Hands out claim ids. Every figure the report prints passes through cite()."""

    def __init__(self) -> None:
        self.claims: list[Claim] = []
        self.missing: list[tuple[str, str]] = []  # (section, what) for every figure that had no value to print
        self.section = ""
        self._blocks = 0

    def cite(self, num: Num, display: str, what: str, kind: str | None = None) -> str:
        if num.value is None and display in (fmt.MISSING, ""):
            if display == fmt.MISSING:  # the reader would see "n/a": that must never pass unnoticed
                self.missing.append((self.section, what))
            return display
        cid = f"c{len(self.claims) + 1}"
        self.claims.append(Claim(cid, self.section, kind or num.kind, what, num.value, list(num.sources),
                                 num.formula, display=display))
        return mark(cid, display)

    def quote(self, fig: Fig, what: str, kind: str = "prior_report") -> str:
        cid = f"c{len(self.claims) + 1}"
        self.claims.append(Claim(cid, self.section, kind, what, None, [fig.source], verified=True, display=str(fig.value)))
        return mark(cid, str(fig.value))

    def stated(self, text: str, what: str, sources: list[Source]) -> str:
        """A standing statement about the report's own figures or inputs, traceable like any other claim."""
        if not sources:
            return text
        cid = f"c{len(self.claims) + 1}"
        self.claims.append(Claim(cid, self.section, "template", what, None, list(dict.fromkeys(sources)), verified=True, display=text))
        return mark(cid, text)

    def block(self, kind: str, text: str = "", **kw) -> Block:
        self._blocks += 1
        return Block(kind, text, id=f"b{self._blocks}", **kw)


def _join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _word(n: int) -> str:
    return NUMBER_WORDS[n] if 0 <= n < len(NUMBER_WORDS) else str(n)


def sleeve_title(name: str, template: dict) -> str:
    word = name.split()[0]
    return template["sleeve_titles"].get(word, name if name.endswith("Portfolio") else f"{word} Portfolio")


def build(facts: Facts, inp: Inputs, flash: Flash, prior: Prior | None, template: dict) -> Draft:
    L = Ledger()
    code = inp.client_code or inp.client_name
    draft = Draft(inp.client_name, code, facts.quarter.code, facts.quarter.label, template["firm"])
    P = lambda text, **kw: L.block("p", text, **kw)  # noqa: E731
    builders = {
        "overview": lambda: _overview(L, P, facts, prior, code),
        "statistics": lambda: _statistics(L, facts),
        "managers": lambda: [L.block("line", re.sub(r"^(\{\{c\d+\|)?([^,]+),", r"\1<b>\2</b>,", L.quote(m, "portfolio manager")), origin="prior")
                             for m in (prior.managers if prior else [])],
        "twr": lambda: _twr(L, P, facts),
        "performance": lambda: _performance(L, P, facts, template["rules"]["featured_per_category"], template),
        "activity": lambda: _activity(L, P, facts, code),
        "market": lambda: _market(L, P, facts, inp, template),
        "allocation": lambda: _allocation(L, P, facts, template),
        "diversification": lambda: _diversification(L, facts, template),
        "compliance": lambda: _compliance(L, facts, template),
        "disclosure": lambda: [P(L.quote(prior.disclosure, "disclosure statement"), origin="prior")]
        if prior and prior.disclosure else [],
        "appendix": lambda: _appendix(L, P, facts, flash, template),
    }
    for spec in template["sections"]:
        if spec["key"] == "sleeves":
            for i, s in enumerate(facts.sleeves):
                title = sleeve_title(s.name, template)
                L.section = title
                draft.sections.append(Section(f"sleeve_{i}", title, 1, True, _sleeve(L, P, s, title, facts.activity.notes if facts.activity else {})))
            continue
        L.section = spec["title"]
        blocks = builders[spec["key"]]()
        if blocks:
            draft.sections.append(Section(spec["key"], spec["title"], spec.get("level", 1), spec.get("page", False), blocks))
    draft.claims, draft.missing = L.claims, L.missing
    return draft


# ---------- sections ----------

def _overview(L: Ledger, P, facts: Facts, prior: Prior | None, code: str) -> list[Block]:
    n, act = facts.nums, facts.activity
    intro = " ".join(L.quote(s, "standing overview sentence") for s in (prior.intro if prior else []))
    n_open, new_open = int(n["n_open"].value or 0), len([x for x in (act.new if act else []) if not x.funded])
    funded = L.cite(n["n_funded"], fmt.count(n["n_funded"].value), "funded investments")
    if n_open == 0:
        split = f"all {funded} funded and carried in the flash"
    else:
        opened = L.cite(n["n_open"], fmt.count(n["n_open"].value), "open approvals", "ic_log")
        when = "approved during the Quarter" if new_open == n_open else \
            f"approved by the Investment Committee ({_word(new_open)} of them during the Quarter)"
        split = f"{funded} funded and carried in the flash, plus {opened} {when} that had not closed by Quarter-end"
    irr = L.cite(n["irr"], fmt.pct(n["irr"].value, 1), "since-inception net IRR")
    multiple = L.cite(n["multiple"], fmt.mult(n["multiple"].value), "net equity multiple")
    absent = [what for what, num in (("since-inception net IRR", n["irr"]), ("net equity multiple", n["multiple"])) if num.value is None]
    # A figure the flash does not carry is named as unreported, not printed mid-sentence as "n/a".
    since = (f"The flash for the Quarter does not report the {' or the '.join(absent)}; "
             f"{'it is' if len(absent) == 1 else 'they are'} shown as {fmt.MISSING} below and flagged for the reviewer."
             if absent else
             f"The funded investments have generated a since-inception net IRR of {irr} and a {multiple} net equity multiple.")
    p1 = (f"{intro} Since inception, approximately "
          f"{L.cite(n['committed_or_approved'], fmt.usd_bn(n['committed_or_approved'].value), 'committed or approved')} "
          f"has been committed or approved for commitment across "
          f"{L.cite(n['n_positions'], fmt.count(n['n_positions'].value), 'individual investment positions')} individual "
          f"investment positions — {split}. {since}").strip()

    share = n["target_share"]
    share_pct = Num(share.value * 100 if share.value is not None else None, share.sources, "allocation share × 100")
    rng = ""
    if prior and prior.allocation_range:
        lo, hi = prior.allocation_range.value
        rng = ", with an allowable range of " + L.quote(Fig(f"{lo:g}–{hi:g}%", prior.allocation_range.source),
                                                         "allowable allocation range")
    p2 = (f"{code} has allocated {L.cite(share_pct, fmt.pct(share_pct.value, 1), 'target share of plan assets')} of "
          f"total plan assets to real estate{rng}. At Quarter-end the Portfolio's net asset value was "
          f"{L.cite(n['nav'], fmt.usd_bn(n['nav'].value), 'NAV')}, which is <b>"
          f"{L.cite(n['nav_pct_plan'], fmt.pct(n['nav_pct_plan'].value, 1), 'NAV as % of plan assets')} of the "
          f"{L.cite(n['plan_assets'], fmt.usd_bn(n['plan_assets'].value), 'total plan assets')} total plan</b> and <b>"
          f"{L.cite(n['nav_pct_target'], fmt.pct(n['nav_pct_target'].value, 1), 'NAV as % of target')} of the "
          f"{L.cite(n['target'], fmt.usd_bn(n['target'].value), 'target allocation')} target real estate allocation</b>.")
    if prior and prior.objective:
        p2 += " " + L.quote(prior.objective, "return objective")
    p3 = (f"The Portfolio returned {L.cite(n['qtr_net'], fmt.pct(n['qtr_net'].value), 'quarter net return')} net of all "
          f"fees during the Quarter and {L.cite(n['yr_net'], fmt.pct(n['yr_net'].value), 'one-year net return')} net "
          f"over the trailing one-year period, against "
          f"{L.cite(n['bench_qtr'], fmt.pct(n['bench_qtr'].value), 'benchmark quarter net return')} and "
          f"{L.cite(n['bench_yr'], fmt.pct(n['bench_yr'].value), 'benchmark one-year net return')} respectively for "
          f"the benchmark.")
    return [P(p1), P(p2), P(p3)]


def _statistics(L: Ledger, facts: Facts) -> list[Block]:
    n = facts.nums
    words = " / ".join(s.name.split()[0] for s in facts.sleeves)
    split = " / ".join(L.cite(s.mv_pct, fmt.pct(s.mv_pct.value, 1), f"{s.name} share of NAV") for s in facts.sleeves)
    rows = [["Statistic", "Value"],
            ["Funded investments", L.cite(n["n_funded"], fmt.count(n["n_funded"].value), "funded investments")],
            ["Approved, not yet closed", L.cite(n["n_open"], fmt.count(n["n_open"].value), "open approvals", "ic_log")],
            ["Total committed or approved", L.cite(n["committed_or_approved"],
                                                   fmt.usd_m(n["committed_or_approved"].value), "committed or approved")],
            ["Of which funded", L.cite(n["funded_committed"], fmt.usd_m(n["funded_committed"].value), "funded commitments")],
            ["Market value (NAV)", L.cite(n["nav"], fmt.usd_m(n["nav"].value), "NAV")],
            ["Real estate as % of total plan assets", L.cite(n["nav_pct_plan"], fmt.pct(n["nav_pct_plan"].value, 1),
                                                             "NAV as % of plan assets")],
            ["NAV as % of target allocation", L.cite(n["nav_pct_target"], fmt.pct(n["nav_pct_target"].value, 1),
                                                     "NAV as % of target")],
            [f"{words} split", split],
            ["Since-inception net IRR", L.cite(n["irr"], fmt.pct(n["irr"].value, 1), "since-inception net IRR")],
            ["Since-inception equity multiple", L.cite(n["multiple"], fmt.mult(n["multiple"].value), "net equity multiple")]]
    return [L.block("table", rows=rows, data={"align": "lr", "widths": [0.44, 0.25]})]


def _twr(L: Ledger, P, facts: Facts) -> list[Block]:
    if not facts.twr:
        return []
    bench = facts.benchmark_label or "benchmark"
    chart = {"type": "bars", "title": "Annualized Time-Weighted Return (net, %)",
             "categories": [f"{y}-Yr" for y, _, _ in facts.twr],
             "series": [{"name": "Portfolio", "values": [p.value for _, p, _ in facts.twr],
                         "labels": [L.cite(p, f"{fmt._round(p.value, 1)}", f"Portfolio {y}-year net TWR") for y, p, _ in facts.twr]},
                        {"name": bench, "values": [b.value for _, _, b in facts.twr],
                         "labels": [L.cite(b, f"{fmt._round(b.value, 1)}", f"{bench} {y}-year net TWR") for y, _, b in facts.twr]}]}
    ahead = [y for y, p, b in facts.twr if p.value > b.value]
    behind = [y for y, p, b in facts.twr if p.value <= b.value]
    span = lambda ys: _join([f"{_word(y)}-" for y in ys[:-1]] + [f"{_word(ys[-1])}-year"]) + \
        (" horizons" if len(ys) > 1 else " horizon")  # noqa: E731
    if not behind:
        lead = f"The Portfolio outperformed the {bench} across the {span(ahead)} shown above"
    elif not ahead:
        lead = f"The Portfolio trailed the {bench} across the {span(behind)} shown above"
    else:
        lead = f"The Portfolio outperformed the {bench} over the {span(ahead)} and trailed it over the {span(behind)} shown above"
    y, p, b = facts.twr[0]
    period = "trailing year" if y == 1 else f"trailing {_word(y)} years"
    text = (f"{lead}, returning {L.cite(p, fmt.pct(p.value), f'Portfolio {y}-year net TWR')} net over the {period} "
            f"against {L.cite(b, fmt.pct(b.value), f'{bench} {y}-year net TWR')} for the benchmark.")
    return [L.block("chart", data=chart), P(text)]


def _role_sentence(L: Ledger, f: FundFacts) -> str:
    parts = []
    for role in f.roles:
        if "contributor" in role:
            parts.append(f"was the Portfolio's {role} to performance during the Quarter, adding "
                         f"{L.cite(f.contribution, fmt.usd(f.contribution.value), f'{f.name} contribution')}")
        elif "detractor" in role:
            parts.append(f"was the Portfolio's {role} during the Quarter, at "
                         f"{L.cite(f.contribution, fmt.usd(f.contribution.value), f'{f.name} contribution')}")
        else:
            parts.append(f"is the Portfolio's {role} at {L.cite(f.mv, fmt.usd_m(f.mv.value), f'{f.name} market value')}")
    return f"<b>{f.name}</b> " + ", and it ".join(parts) + "."


def _performance(L: Ledger, P, facts: Facts, featured_n: int, template: dict) -> list[Block]:
    n = facts.nums
    app = n["appreciation"]
    app_word = "depreciation" if (app.value or 0) < 0 else "appreciation"
    p1 = (f"The Portfolio generated approximately {L.cite(n['income'], fmt.usd_m(n['income'].value), 'gross income')} "
          f"of gross income and {L.cite(app, fmt.usd_m(app.value), app_word)} of {app_word} during the Quarter, "
          f"resulting in a total gross return of {L.cite(n['qtr_gross'], fmt.pct(n['qtr_gross'].value), 'quarter gross return')} "
          f"({L.cite(n['qtr_net'], fmt.pct(n['qtr_net'].value), 'quarter net return')} net of all fees). The NAV of the "
          f"Portfolio was {L.cite(n['nav'], fmt.usd_m(n['nav'].value), 'NAV')} at Quarter-end, compared with a "
          f"beginning market value of {L.cite(n['begin_nav'], fmt.usd_m(n['begin_nav'].value), 'beginning market value')}.")
    featured = list(dict.fromkeys(f.name for f in facts.contributors + facts.detractors + facts.positions))
    by_name = {f.name: f for f in facts.funds}
    rows = [["Fund", "Role", "Income", "Apprec.", "Fees", "Contribution"]]
    for name in featured:
        f = by_name[name]
        roles = _join(f.roles)
        rows.append([f.name, roles[0].upper() + roles[1:],
                     L.cite(f.income, fmt.plain(f.income.value), f"{f.name} gross income"),
                     L.cite(f.appreciation, fmt.plain(f.appreciation.value), f"{f.name} appreciation"),
                     L.cite(f.fees, fmt.plain(f.fees.value), f"{f.name} manager fees"),
                     L.cite(f.contribution, fmt.plain(f.contribution.value), f"{f.name} contribution")])
    out = [P(p1), L.block("h2", "Attribution — Quarterly Dollar Contribution"),
           L.block("table", rows=rows, data={"align": "llrrrr", "widths": [0.25, 0.29, 0.11, 0.12, 0.09, 0.14]}),
           L.block("note", L.stated(template["text"]["contribution_note"], "how contributions are rounded",
                                    [s for x in featured for s in by_name[x].contribution.sources]), origin="template"),
           P(" ".join(_role_sentence(L, by_name[x]) for x in featured))]
    if facts.n_negative < featured_n:  # SPEC §1.4 edge case: say so when fewer funds detracted than the report features
        ranked = [f for f in facts.funds if f.contribution.value is not None and f not in facts.detractors]
        tail = "every other fund contributed positively" if all(f.contribution.value > 0 for f in ranked) else \
            "no other fund had a negative dollar contribution"
        lead = "No fund detracted from performance during the Quarter" if facts.n_negative == 0 else \
            f"Only {_word(facts.n_negative)} fund{'s' if facts.n_negative != 1 else ''} detracted from performance during the Quarter"
        out.append(P(f"{lead}; {tail}."))
    return out


def _fund_line(L: Ledger, f: FundFacts, note=None) -> str:
    mv = L.cite(f.mv, fmt.usd_m(f.mv.value), f"{f.name} market value")
    ltv = f"{L.cite(f.ltv, fmt.pct(f.ltv.value, 1), f'{f.name} LTV')} LTV" if f.ltv.value is not None else "no LTV reported"
    has_return = f.net_qtr.value is not None
    net = L.cite(f.net_qtr, fmt.pct(f.net_qtr.value), f"{f.name} quarter net return") if has_return else ""
    if not f.roles and f.mv.value == 0:  # a fund wound down to a zero balance is not described as a holding
        tail = f"; the flash reports a {net} net return for the Quarter on its residual balance" if has_return else ""
        logged = ""
        if note:  # say why, in the committee's own words, where the log records it
            said = L.quote(Fig(note.text, note.sources["Recommendation"]), f"{f.name}: committee log note", "ic_log")
            logged = f' The Investment Committee log for the Quarter records: "{said}".'
        return f"<b>{f.name}</b> had no market value remaining at Quarter-end ({mv}){tail}.{logged}"
    if not f.roles and not has_return:
        return (f"<b>{f.name}</b> had a market value of {mv} at Quarter-end and {ltv}; the flash reports no quarterly "
                "return for the Fund.")
    if not f.roles:
        return f"<b>{f.name}</b> returned {net} net during the Quarter, with a market value of {mv} and {ltv}."
    app_word = "depreciation" if (f.appreciation.value or 0) < 0 else "appreciation"
    returned = f"The Fund returned {net} net during the Quarter on" if has_return else \
        "The flash reports no quarterly return for the Fund; it recorded"
    return (f"<b>{f.name}</b> was the Portfolio's {_join(f.roles)}. {returned} "
            f"{L.cite(f.income, fmt.usd(f.income.value), f'{f.name} gross income')} of income and "
            f"{L.cite(f.appreciation, fmt.usd(f.appreciation.value), f'{f.name} appreciation')} of {app_word}, "
            f"contributing {L.cite(f.contribution, fmt.usd(f.contribution.value), f'{f.name} contribution')}. Its market "
            f"value was {mv} at Quarter-end and it carried {ltv}.")


def _sleeve(L: Ledger, P, s, title: str, notes: dict) -> list[Block]:
    out = [P(f"The {title} represented approximately "
             f"{L.cite(s.mv_pct, fmt.pct(s.mv_pct.value, 1), f'{s.name} share of NAV')} of the Portfolio's market value "
             f"at Quarter-end and generated a {L.cite(s.net_qtr, fmt.pct(s.net_qtr.value), f'{s.name} quarter net return')} "
             f"net return during the Quarter.")]
    for f in s.funds:
        out.append(P(_fund_line(L, f, notes.get(canonical(f.name)[0]))))
        if f.roles:  # featured funds get manager commentary, written later by narrative.py
            out.append(P("", origin="ai", status="pending", slot={"type": "fund_commentary", "subject": f.name}))
    return out


def _activity(L: Ledger, P, facts: Facts, code: str) -> list[Block]:
    act = facts.activity
    if act is None:
        return []
    out: list[Block] = []
    if not act.new:
        out.append(P(f"No new commitments were approved for {code} during the Quarter."))
    else:
        k = len(act.new)
        count = Num(float(k), [x.approved.sources["Committee Action"] for x in act.new], "count of approvals this Quarter")
        unfunded = [x for x in act.new if not x.funded]
        if not unfunded:
            status = ("It" if k == 1 else "Each") + " closed during the Quarter and is carried in the flash."
        elif len(unfunded) == k:
            status = {1: "It had not", 2: "Neither had"}.get(k, "None had") + " closed or funded by Quarter-end; accordingly " + \
                ("it is" if k == 1 else "they are") + " reflected here as new investment activity rather than in funded holdings or performance."
        else:
            status = (f"{_word(len(unfunded)).capitalize()} had not closed or funded by Quarter-end and "
                      f"{'is' if len(unfunded) == 1 else 'are'} reflected here only; the remainder closed during the Quarter "
                      "and are carried in the flash.")
        # Whether an approval has closed is read from two places: its row in the log and the fund rows of the flash.
        status = L.stated(status, "whether the new commitments are carried in the flash",
                          count.sources + facts.nums["n_funded"].sources)
        out.append(P(f"During the Quarter the Investment Committee approved {L.cite(count, fmt.count(k), 'new commitments', 'ic_log')} "
                     f"new commitment{'s' if k != 1 else ''} for {code}. {status}"))
        for x in act.new:
            amount = Num(x.amount, [x.approved.sources["Recommendation"]])
            when = Num(None, [x.approved.sources["Meeting Date"]])
            month = f"{MONTHS[x.approved.when.month - 1]} {x.approved.when.year}"
            out.append(L.block("lead", f"{x.fund} — {L.cite(amount, fmt.usd_m(x.amount), f'{x.fund} commitment', 'ic_log')}, "
                                       f"approved {L.cite(when, month, f'{x.fund} approval date {x.approved.when.isoformat()}', 'ic_log')}"))
            if not x.funded:  # a funded commitment is described with the holdings, from its manager report
                out.append(P("", origin="ai", status="pending", slot={"type": "strategy", "subject": x.fund}))
    for r in act.reversals:
        amount = Num(r.amount, [r.approved.sources["Recommendation"]])
        month = f"{MONTHS[r.approved.when.month - 1]} {r.approved.when.year}"
        action = Num(None, [r.reversed.sources["Committee Action"], r.reversed.sources["Recommendation"]])
        verb = "was withdrawn" if norm(r.reversed.action) == "withdrawn" else norm(r.reversed.action)
        reason = f"; {L.cite(action, r.reason, f'{r.fund} reversal reason', 'ic_log')}" if r.reason else ""
        out.append(P(f"The {L.cite(amount, fmt.usd_m(r.amount), f'{r.fund} commitment', 'ic_log')} commitment to {r.fund} "
                     f"approved in {month} {L.cite(action, verb, f'{r.fund} reversal {r.reversed.when.isoformat()}', 'ic_log')} "
                     f"during the Quarter{reason}."))
    return out


def _market(L: Ledger, P, facts: Facts, inp: Inputs, template: dict) -> list[Block]:
    out = [P("", origin="ai", status="pending", slot={"type": "market", "subject": inp.deck or ""})]
    top = [f"{k} at {L.cite(v, fmt.pct(v.value, 1), f'{k} share')}"
           for k, v in sorted(facts.property_mix, key=lambda kv: -(kv[1].value or 0)) if v.value][:2]
    if inp.deck and top:  # ties the market view to the holdings, as the prior report does, with figures from the flash
        out.append(P(template["text"]["market_exposure"].format(sectors=" and ".join(top)), origin="template"))
    if inp.deck and facts.benchmark_label:
        out.append(L.block("note", L.stated(template["text"]["market_note"].format(benchmark=facts.benchmark_label),
                                            "market figures are not the client benchmark", [Source(inp.deck)]), origin="template"))
    return out


def _allocation(L: Ledger, P, facts: Facts, template: dict) -> list[Block]:
    if not facts.allocation:  # the section stays, so a missing exhibit is visible in the report and not only in the review
        return [P(template["text"]["allocation_unavailable"], origin="template", status="unavailable")]
    n = facts.nums
    first, last = facts.allocation[0], facts.allocation[-1]
    m = lambda num, what: L.cite(num, fmt.usd_m(num.value, 0), what)  # noqa: E731
    text = (f"Over the period shown the Portfolio's net asset value moved from {m(first[2], f'NAV {first[0]}')} in "
            f"{first[0]} to {m(last[2], f'NAV {last[0]}')} in {last[0]}, while the target allocation moved from "
            f"{m(first[1], f'target {first[0]}')} to {m(last[1], f'target {last[0]}')}. At Quarter-end the flash reports a "
            f"net asset value of {L.cite(n['nav'], fmt.usd_m(n['nav'].value), 'NAV')} against a target of "
            f"{L.cite(n['target'], fmt.usd_m(n['target'].value), 'target allocation')}.")
    for code in ("allocation_mismatch", "allocation_restated"):  # each disagreement is said in the report, not only flagged
        if any(i.code == code for i in facts.issues):
            text += " " + template["text"][code]
    for code, target, nav in facts.allocation:  # the plotted points, so the chart is traceable too
        L.cite(target, fmt.usd_m(target.value, 0), f"allocation history: target {code}")
        L.cite(nav, fmt.usd_m(nav.value, 0), f"allocation history: NAV {code}")
    chart = {"type": "lines", "title": "Target Allocation vs Net Asset Value ($MM)",
             "categories": [a[0] for a in facts.allocation],
             "series": [{"name": "Target allocation", "values": [a[1].value / 1e6 for a in facts.allocation]},
                        {"name": "NAV", "values": [a[2].value / 1e6 for a in facts.allocation]}]}
    return [P(text), L.block("chart", data=chart)]


def _diversification(L: Ledger, facts: Facts, template: dict) -> list[Block]:
    out = []
    if facts.property_mix:
        out.append(L.block("chart", data={
            "type": "pie", "title": "Property Type Diversification",
            "categories": [f"{k} — {L.cite(v, fmt.pct(v.value, 1), f'{k} share')}" for k, v in facts.property_mix],
            "series": [{"name": "share", "values": [v.value for _, v in facts.property_mix]}]}))
    if facts.region_mix:
        ordered = sorted(facts.region_mix, key=lambda kv: (-kv[1].value, kv[0]))
        out.append(L.block("chart", data={
            "type": "hbars", "title": "Geographic Diversification (% of market value)",
            "categories": [k for k, _ in ordered],
            "series": [{"name": "share", "values": [v.value for _, v in ordered],
                        "labels": [L.cite(v, fmt.pct(v.value, 1), f"{k} share") for k, v in ordered]}]}))
    look, level = facts.nums["ex_us_look_through"], facts.nums["ex_us_fund_level"]
    if look.value is not None and level.value is not None:
        out.append(L.block("note", template["text"]["ex_us_note"].format(
            look_through=L.cite(look, fmt.pct(look.value, 1), "look-through Ex-US exposure"),
            fund_level=L.cite(level, fmt.pct(level.value, 1), "fund-level Ex-US exposure")), origin="template"))
    return out


def _compliance(L: Ledger, facts: Facts, template: dict) -> list[Block]:
    if not facts.compliance:
        return []
    rows = [["Guideline", "Limit", "Actual", "Status"]]
    for r in facts.compliance:
        if not r.actual:
            actual = fmt.MISSING
        elif r.kind == "sector":
            a = r.actual[0]
            actual = f"{L.cite(a, fmt.pct(a.value, 1), 'largest sector concentration')} ({a.label})"
        elif r.kind == "ex_us":
            actual = f"{L.cite(r.actual[0], fmt.pct(r.actual[0].value, 1), 'fund-level Ex-US exposure')} Ex-US"
        elif r.kind == "ltv":
            actual = " / ".join(f"{L.cite(a, fmt.pct(a.value, 1), f'{a.label} LTV')} {a.label}" for a in r.actual)
        else:
            p, b = r.actual
            actual = (f"{L.cite(p, fmt.pct(p.value), 'one-year net return')} vs "
                      f"{L.cite(b, fmt.pct(b.value), 'benchmark one-year net return')} (1-Yr)")
        limit = L.quote(Fig(r.limit_text, r.limit_sources[0]), f"limit for {r.name}")
        rows.append([r.name, limit, actual, r.status])
    return [L.block("table", rows=rows, data={"align": "llll", "widths": [0.3, 0.2, 0.3, 0.2]}),
            L.block("note", L.stated(template["text"]["ltv_note"], "how leverage is reported", [
                s for r in facts.compliance if r.kind == "ltv" for a in r.actual for s in a.sources]), origin="template")]


# ---------- appendix: the flash itself, table by table ----------

def _cell(L: Ledger, row, key: str, what: str, blank: str = "–") -> str:
    f = row.fig(key) if row else None
    if f is None or not isinstance(f.value, (int, float)):
        return blank if f is None else str(f.value)
    num, k = Num(float(f.value), [f.source]), norm(key)
    if "ltv" in k.split():
        shown = fmt.pct(num.value, 1)
    elif k.endswith("multiple"):
        shown = fmt.mult(num.value)
    elif "vintage" in k:
        shown = str(int(num.value))
    elif "%" in key or "|" in key or "irr" in k.split():
        shown = fmt.pct(num.value)
    elif k in ("gross income", "manager fees", "appreciation"):
        shown = fmt.plain(num.value)
    else:
        shown = fmt.usd(num.value)
    return L.cite(num, shown, what)


def _flash_table(L: Ledger, table, keys: list[tuple[str, str]], extra: list = (), first: str = "Investment",
                 skip_on_totals: tuple[str, ...] = ("Vintage",)) -> list[list[str]]:
    rows = [[first] + [h for _, h in keys]]
    line = lambda r, total=False: [r.label] + [  # noqa: E731
        "" if total and k in skip_on_totals else _cell(L, r, k, f"{r.label} {h}") for k, h in keys]
    for s in table.sleeves:  # each sleeve's subtotal follows its funds, as in the flash
        rows += [line(f) for f in s.funds] + [line(s.subtotal, True)]
    if (tot := table.other(c.TOTAL_ROW)) is not None:
        rows.append(line(tot, True))
    for r in extra:  # e.g. the benchmark row: show only the figures it actually has
        if r is not None:
            rows.append([r.label] + [_cell(L, r, k, f"{r.label} {h}", blank="") if r.num(k) else "" for k, h in keys])
    return rows


def _appendix(L: Ledger, P, facts: Facts, flash: Flash, template: dict) -> list[Block]:
    out = [P(template["text"]["appendix_intro"].format(quarter=facts.quarter.label), origin="template")]
    table = lambda title, rows, **data: out.extend(  # noqa: E731
        [L.block("h2", title), L.block("table", rows=rows, data={"small": True, **data})])

    comp = [(k, v) for k, v in flash.composition.items() if not k.endswith(" share")]
    if comp:
        table("Portfolio Composition", [[k for k, _ in comp],
                                        [L.cite(Num(float(v.value), [v.source]), fmt.usd(v.value), k) for k, v in comp]],
              align="r" * len(comp))
    if flash.summary:
        keys = list(flash.summary.cells)
        table("Performance Summary (%)", [[""] + [k.replace(" (%)", "").replace("|", " ") for k in keys],
                                          [flash.summary.label] + [_cell(L, flash.summary, k, f"summary {k}") for k in keys]])
    table("Investment Schedule", _flash_table(L, flash.funding, [(k, k.replace(" Amount", "").replace(" Commitments", ""))
                                                                 for k in flash.funding.keys]))
    short = {"Beginning Market Value ($)": "Beginning MV", "Contributions": "Contrib.", "Distributions": "Distrib.",
             "Gross Income": "Income", "Manager Fees": "Fees", "Appreciation": "Apprec.", "Market Value ($)": "Ending MV"}
    table("Cash Activity", _flash_table(L, flash.cash, [(k, short.get(k, k)) for k in flash.cash.keys]))
    in_flash = {norm(k): k for k in flash.returns.keys}
    want = [k for k in flash.returns.keys if k.split("|")[0] == "Quarter"] + \
           [in_flash[x] for x in ("1 year s net", "net irr", "net multiple", "market value") if x in in_flash]
    head = lambda k: k.replace("Quarter|", "Qtr ").replace("(s)|", " ").replace(" ($)", "")  # noqa: E731
    table("Returns and Multiples (%)", _flash_table(L, flash.returns, [(k, head(k)) for k in want],
                                                    extra=[flash.benchmark_row(flash.returns)]))
    for title, mix, first in (("Property Type Diversification (%)", facts.property_mix, "Property Type"),
                              ("Geographic Diversification (%)", facts.region_mix, "Region")):
        if mix:
            table(title, [[first] + [k for k, _ in mix],
                          ["Total Portfolio"] + [L.cite(v, fmt.pct(v.value), f"{k} share") for k, v in mix]])
    if facts.twr:
        bench = facts.benchmark_label or "Benchmark"
        table("Annualized Net Time-Weighted Return (%)",
              [["Investment"] + [f"{y} Year" for y, _, _ in facts.twr],
               [bench] + [L.cite(b, fmt.pct(b.value), f"{bench} {y}-year net TWR") for y, _, b in facts.twr],
               ["Portfolio"] + [L.cite(p, fmt.pct(p.value), f"Portfolio {y}-year net TWR") for y, p, _ in facts.twr]])
    level, us = facts.nums["ex_us_fund_level"], facts.nums["us"]
    if level.value is not None:
        text = f"Fund-level Ex-US classification: {L.cite(level, fmt.pct(level.value, 1), 'fund-level Ex-US exposure')} of market value."
        if us.value is not None:
            text += f" US Portfolio: {L.cite(us, fmt.pct(us.value, 1), 'US Portfolio share')}."
        out.append(L.block("note", text))
    return out
