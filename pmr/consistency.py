"""Cross-document checks: where two inputs state the same fact, they should agree.

The flash workbook stays the source of every figure. A disagreement never changes a number; it becomes
a warning the reviewer sees, naming both documents.
"""

from __future__ import annotations

import re

from .compute import Check, Facts
from .contracts import Issue, Source, norm
from .documents import Doc
from .prior_report import Prior

_NAV = re.compile(r"(?i)net asset value\s*\$\s*([\d,]{7,})")
_COMMITMENT = re.compile(r"(?i)commitment[^\n$]*\s*\$\s*([\d,]{7,})")


def _amount(pattern: re.Pattern, text: str) -> float | None:
    m = pattern.search(text)
    return float(m.group(1).replace(",", "")) if m else None


def check(facts: Facts, flash_pdf: Doc | None, docs: list[Doc], prior: Prior | None, titles: list[str]) -> tuple[list[Check], list[Issue]]:
    checks: list[Check] = []
    issues: list[Issue] = []

    def record(name: str, ok: bool, detail: str, section: str | None, *sources: Source) -> None:
        checks.append(Check(name, ok, detail))
        if not ok:
            issues.append(Issue("warning", "documents_disagree", f"Cross-document check failed — {name}: {detail}", section, sources=list(sources)))

    if flash_pdf:
        text = flash_pdf.text
        missing = [f.name for f in facts.funds if f.mv.value is not None and f"{f.mv.value:,.0f}" not in text]
        record("Flash PDF matches the flash workbook (fund market values)", not missing,
               "all fund market values agree" if not missing else "the PDF does not show the workbook's market value for " + ", ".join(missing),
               "Appendix", Source(flash_pdf.rel))

    by_fund = {d.fund: d for d in docs if d.fund}
    for f in facts.funds:
        doc = by_fund.get(f.name)
        nav = _amount(_NAV, doc.text) if doc else None
        if nav is not None and f.mv.value is not None:
            record(f"{f.name}: manager-reported NAV matches the flash", nav == round(f.mv.value),
                   f"manager report ${nav:,.0f}, flash ${f.mv.value:,.0f}", "Performance Update", Source(doc.rel, page=1), *f.mv.sources)
    for x in (facts.activity.new if facts.activity else []):
        doc = by_fund.get(x.fund)
        stated = _amount(_COMMITMENT, doc.text) if doc else None
        if stated is not None and x.amount is not None:
            record(f"{x.fund}: commitment in the strategy document matches the IC log", stated == x.amount,
                   f"strategy document ${stated:,.0f}, IC log ${x.amount:,.0f}", "Recent Investment Activity",
                   Source(doc.rel, page=1), x.approved.sources["Recommendation"])

    if prior and prior.contents:
        known = {norm(t) for t in prior.contents}
        new = [t for t in titles if norm(t) not in known]
        record("Section titles match the prior report's contents page", not new,
               "all titles appear in the prior report" if not new else "not in the prior report: " + ", ".join(new), None, Source(prior.file))
    return checks, issues
