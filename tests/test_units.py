"""One small test per piece of logic that could be wrong on its own."""

import pytest

from pmr import fmt, search, verify
from pmr.compute import FundFacts, Num, select
from pmr.contracts import Quarter
from pmr.entities import Resolver, canonical
from pmr.ic_log import parse_amount
from pmr.report import MARKER, Draft


def test_formatting_rounds_half_up_and_reads_back():
    assert fmt.pct(2.675) == "2.68%" and fmt.usd(-469293.5) == "-$469,294" and fmt.plain(-187176) == "(187,176)"
    assert fmt.usd_m(436_116_069) == "$436.1M" and fmt.pct(-0.004) == "0.00%"
    value, half = fmt.parse("$436.1M")
    assert abs(value - 436_116_069) <= half
    assert fmt.parse("(187,176)")[0] == -187176


def test_quarter_arithmetic():
    q = Quarter.parse("4q25")
    assert (q.code, q.label, q.next().code, q.prev().code) == ("4Q25", "Fourth Quarter 2025", "1Q26", "3Q25")
    with pytest.raises(ValueError):
        Quarter.parse("5Q25")


def test_entity_rules_merge_only_true_equivalents():
    r = Resolver(["Ironwood Value-Add Fund III", "Meridian Opportunity Fund V", "Meridian Opportunity Fund IV"])
    assert r.resolve("Ironwood Value-Add Fund 3, L.P.", "t").entity == "Ironwood Value-Add Fund III"
    assert r.resolve("ironwood value add fund three", "t").status == "rule"
    assert r.resolve("Meridian Opportunity Fund VI", "t").entity is None  # a different fund, not a near miss to merge
    near = r.resolve("Ironwood Value Fund III", "t")
    assert near.entity is None and near.status == "ambiguous" and "not merged" in near.reason
    assert canonical("U.S. Real Estate Fd, LLC")[0] == "us real estate fund"


def test_commitment_amounts():
    assert parse_amount("Approve a commitment of up to USD20 million to X") == 20_000_000
    assert parse_amount("Approve 1Q25 IC procedures") is None


def _fund(name, contribution, mv):
    n = lambda v: Num(v)  # noqa: E731
    return FundFacts(name, "S", n(mv), n(0), n(0), n(0), n(0), n(0), n(contribution), n(0))


def test_selection_by_rank_with_overlap_shortfall_and_tie():
    funds = [_fund("A", 5.0, 100), _fund("B", 3.0, 90), _fund("C", -1.0, 300), _fund("D", 3.0, 10), _fund("E", None, 50)]
    pos, neg, held, issues = select(funds, 2)
    assert [f.name for f in pos] == ["A", "B"] and [f.name for f in neg] == ["C"] and [f.name for f in held] == ["C", "A"]
    assert funds[2].roles == ["largest detractor", "largest individual position"]  # one fund, both roles
    assert [i.code for i in issues] == ["ranking_tie"]  # B and D tie for second: reported, not hidden


def test_search_finds_the_passage_and_works_without_embeddings():
    passages = ["Leverage remained conservative."] * 30 + ["Gateway Logistics Center was marked up after lease-up."] + ["Outlook is stable."] * 30
    keep, method = search.rank(passages, "which asset was marked up after lease-up", None, 3)
    assert 30 in keep and method.startswith("keyword")


def test_verification_catches_a_wrong_number(golden, inputs):
    review, folder, state = golden
    draft = Draft.from_json(state["draft"])
    assert verify.check(draft, folder / review["pdf"], inputs) == []
    claim = next(c for c in draft.claims if c.kind == "flash" and isinstance(c.value, float) and c.value > 1e6)
    claim.value += 1.0  # the report now disagrees with the workbook cell
    assert "source_mismatch" in {i.code for i in verify.check(draft, None, inputs)}
    claim.value -= 1.0
    block = next(b for b in draft.blocks() if "$436.1M" in b.text)
    block.text = block.text.replace("$436.1M", "$463.1M")  # a transposed figure in the prose
    found = verify.check(draft, folder / review["pdf"], inputs)
    assert {i.code for i in found} == {"display_mismatch", "not_in_output"} and all(i.level == "blocker" for i in found)
    assert MARKER.search(block.text)
