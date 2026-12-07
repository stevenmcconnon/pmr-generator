"""Whole packages the system has never seen, written by tools/make_package.py: another client, quarter,
number of sleeves, fund list, guideline limits and committee log. The expected answers are worked out by
that script from its own numbers, with no code in common with the generator under test."""

import json
import re
import sys
from pathlib import Path

import pymupdf
import pytest

from pmr import fmt, pipeline
from pmr.report import Draft, plain_text

sys.path.insert(0, str(Path(__file__).parent.parent / "tools"))
import make_package  # noqa: E402


@pytest.fixture(scope="module", params=list(make_package.SCENARIOS))
def run(request, tmp_path_factory):
    root = tmp_path_factory.mktemp(request.param)
    expected = make_package.build(request.param, root / "inputs")
    mp = pytest.MonkeyPatch()
    mp.delenv("ANTHROPIC_API_KEY", raising=False)
    mp.delenv("OPENAI_API_KEY", raising=False)
    review = pipeline.start(expected["code"], expected["quarter"], root / "inputs", root / "runs")
    mp.undo()
    folder = pipeline.run_dir(root / "runs", expected["code"], expected["quarter"])
    with pymupdf.open(folder / review["pdf"]) as doc:
        text = " ".join(" ".join(pg.get_text().split()) for pg in doc)
    return expected, review, Draft.from_json(pipeline.state_of(folder)["draft"]), text, folder


def _table(draft, key):
    block = next(b for s in draft.sections if s.key == key for b in s.blocks if b.kind == "table")
    return [[plain_text(c) for c in r] for r in block.rows[1:]]


def test_runs_clean_and_foots(run):
    expected, review, draft, text, folder = run
    assert review["status"] == "draft" and review["blockers"] == 0, [i["message"] for i in review["issues"]]
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert all(c["ok"] for c in manifest["footing_checks"])
    assert not re.search("CPERS|Cascadia|Redwood|Cornerstone|Meridian", text)  # nothing of the sample client


def test_selection_and_contributions(run):
    expected, review, draft, text, folder = run
    rows = _table(draft, "performance")
    got = {r[0]: ({x.strip().lower() for x in re.split(r",| and ", r[1]) if x.strip()}, r[5]) for r in rows}
    want = {name: ({x.lower() for x in roles}, fmt.plain(expected["contributions"][name]))
            for name, roles in expected["roles"].items()}
    assert got == want


def test_headline_figures(run):
    expected, review, draft, text, folder = run
    for figure in (fmt.usd_m(expected["nav"]), fmt.usd_m(expected["committed_or_approved"]),
                   f"{expected['positions']} individual", fmt.pct(expected["qtr_net"]), fmt.pct(expected["qtr_gross"]),
                   fmt.pct(expected["irr"], 1), fmt.mult(expected["multiple"]),
                   f"allowable range of {expected['range'][0]}–{expected['range'][1]}%"):
        assert figure in text, figure
    for title in expected["sleeve_titles"]:
        assert title in text, title
    for item in expected["open"]:
        assert f"{item['fund']} — {fmt.usd_m(item['amount'])}, approved {item['month']}" in text
    for fund in expected["reversed"]:
        assert fund in text
    for never in ("Aspen Core", "Fairmount", "Cedar Point"):  # another client, another category, no decision
        assert never not in text


def test_compliance(run):
    expected, review, draft, text, folder = run
    rows = {r[0]: r for r in _table(draft, "compliance")}
    c = expected["compliance"]
    status = lambda ok: "In compliance" if ok else "Out of compliance"  # noqa: E731
    sector = next(r for k, r in rows.items() if "sector" in k.lower())
    assert sector[-1] == status(c["sector"]["ok"]) and f"{fmt.pct(c['sector']['actual'], 1)} ({c['sector']['name']})" in sector[2]
    ltv = next(r for k, r in rows.items() if "everage" in k)
    assert ltv[-1] == status(c["ltv"]["ok"]) and all(fmt.pct(x, 1) in ltv[2] for x in c["ltv"]["actual"])
    ret = next(r for k, r in rows.items() if "eturn" in k)
    assert ret[-1] == status(c["ret"]["ok"]) and all(fmt.pct(x) in ret[2] for x in c["ret"]["actual"])
    if c["ex_us"]:
        ex = next(r for k, r in rows.items() if "ocation" in k)
        assert ex[-1] == status(c["ex_us"]["ok"]) and fmt.pct(c["ex_us"]["actual"], 1) in ex[2]
    breached = [k for k, v in c.items() if v and not v["ok"]]
    flagged = [i for i in review["issues"] if "compliance" in i["message"].lower() and i["needs_ack"]]
    assert bool(breached) == bool(flagged)  # a breach must be put in front of the reviewer, and only a breach


def test_evidence_gaps_are_reported(run):
    expected, review, draft, text, folder = run
    messages = " ".join(i["message"] for i in review["issues"])
    assert f"No manager report was found for {expected['no_report']}" in messages
    assert expected["bystander"] not in text.split("Appendix A")[0].split("Performance Update")[1].split("Portfolio")[0]
    if expected["nav_disagrees"]:
        assert re.search(rf"check failed — {re.escape(expected['nav_disagrees'])}", messages)
