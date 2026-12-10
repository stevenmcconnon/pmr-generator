"""One small test per piece of logic that could be wrong on its own."""

import pytest
import pymupdf

from pmr import fmt, render, search, verify
from pmr.compute import FundFacts, Num, select
from pmr.contracts import Claim, Quarter, Source
from pmr.entities import Resolver, canonical
from pmr.ic_log import parse_amount
from pmr.report import MARKER, Block, Draft, Section, load_template, mark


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


def test_pdf_verification_catches_wrong_table_value_despite_a_correct_duplicate(tmp_path):
    template = load_template()
    d = Draft("Test Client", "TC", "4Q25", "Fourth Quarter 2025", template["firm"])
    d.sections = [Section("test", "Verification", blocks=[Block(
        "table", rows=[["Line", "Amount"], ["Intended", mark("c1", "$100")], ["Other", mark("c2", "$100")]], id="t")])]
    d.claims = [Claim(f"c{i}", "Verification", "ic_log", f"Row {i}", 100.0, [Source("log.xlsx")], display="$100")
                for i in (1, 2)]
    original, altered = tmp_path / "original.pdf", tmp_path / "altered.pdf"
    started, regions = render.render(d, template, original, final=False)
    assert verify.check(d, original, tmp_path, started, regions) == []
    with pymupdf.open(original) as doc:
        page_number, rect = regions["c1"][0]
        page = doc[page_number - 1]
        hit = next(r for r in page.search_for("$100") if r.intersects(pymupdf.Rect(rect)))
        spans = [s for b in page.get_text("dict")["blocks"] for ln in b.get("lines", []) for s in ln["spans"]]
        span = next(s for s in spans if s["text"] == "$100" and hit.intersects(pymupdf.Rect(s["bbox"])))
        page.add_redact_annot(hit, fill=False)
        page.apply_redactions()
        page.insert_text(span["origin"], "$900", fontsize=span["size"])
        assert "$100" in page.get_text() and "$900" in page.get_text()
        doc.save(altered)
    issues = verify.check(d, altered, tmp_path, started, regions)
    assert [(i.code, i.message.split(" (")[0]) for i in issues] == [("not_in_output", "Row 1")]


def test_prior_report_allocation_table_is_read_but_chart_axis_labels_are_not(tmp_path):
    """The prior report is the baseline (§1.12): a history that restates what it printed has to be noticed."""
    import pymupdf
    from pmr import prior_report

    def pdf(name, lines):
        doc = pymupdf.open()
        doc.new_page().insert_text((72, 72), "\n".join(["Client Name", "Performance Measurement Report", "Fourth Quarter 2025", *lines]))
        doc.save(tmp_path / name)
        return prior_report.load(tmp_path / name, name)

    table = pdf("t.pdf", ["Allocation Over Time", "2Q25", "491", "424", "3Q25", "489", "437", "4Q25", "496", "436"])
    assert table.allocation == {"2Q25": (491.0, 424.0), "3Q25": (489.0, 437.0), "4Q25": (496.0, 436.0)}
    assert pdf("c.pdf", ["3Q25", "320", "360"]).allocation == {}
