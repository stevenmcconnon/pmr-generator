"""The supplied 4Q25 package must produce these answers. They were worked out by hand from the flash and
the IC log using the SPEC's rules, independently of the code, and are the regression baseline."""

import json

import pymupdf

from pmr import pipeline, verify
from pmr.report import Draft, plain_text


def _text(folder, review):
    with pymupdf.open(folder / review["pdf"]) as doc:
        return " ".join(" ".join(pg.get_text().split()) for pg in doc)


def test_no_blockers_and_every_check_passes(golden):
    review, folder, state = golden
    assert review["status"] == "draft" and review["blockers"] == 0 and review["can_finalize"]
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert len(manifest["footing_checks"]) > 50 and all(c["ok"] for c in manifest["footing_checks"])
    assert all(c["ok"] for c in manifest["cross_document_checks"])


def test_selection_roles_and_order(golden):
    review, folder, state = golden
    draft = Draft.from_json(state["draft"])
    table = next(b for s in draft.sections if s.key == "performance" for b in s.blocks if b.kind == "table")
    rows = [[plain_text(c) for c in r] for r in table.rows[1:]]
    assert [(r[0], r[1], r[5]) for r in rows] == [
        ("Redwood Logistics Trust", "Largest contributor and second-largest individual position", "1,367,036"),
        ("Ironwood Value-Add Fund III", "Second-largest contributor", "1,036,289"),
        ("Meridian Opportunity Fund V", "Largest detractor", "(469,294)"),
        ("Cornerstone Core Property Fund", "Second-largest detractor and largest individual position", "(187,176)"),
    ]


def test_headline_figures_are_printed(golden):
    review, folder, state = golden
    text = _text(folder, review)
    for figure in ("$436.1M", "$456.8M", "14 individual", "1.28%", "1.52%", "9.3%", "1.45x", "$4.96 billion",
                   "Northgate Logistics Partners — $40.0M, approved October 2025",
                   "Ridgeline Value Fund IV — $25.0M, approved November 2025"):
        assert figure in text, figure
    assert "Alder Creek" in text and "Sentinel" in text  # reversals of earlier approvals are reported
    assert "Kestrel" not in text.split("Appendix A")[0].split("Strategic Portfolio")[0]  # a report existing is not a reason to feature


def test_compliance(golden):
    review, folder, state = golden
    draft = Draft.from_json(state["draft"])
    table = next(b for s in draft.sections if s.key == "compliance" for b in s.blocks if b.kind == "table")
    rows = [[plain_text(c) for c in r] for r in table.rows[1:]]
    assert all(r[-1] == "In compliance" for r in rows) and len(rows) == 4
    joined = " ".join(" ".join(r) for r in rows)
    for figure in ("36.2% (Industrial)", "34.0%", "37.7%", "9.6%", "5.46%", "2.66%"):
        assert figure in joined, figure


def test_every_figure_is_traceable_and_verified(golden):
    review, folder, state = golden
    claims = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))["claims"]
    assert len(claims) > 500
    assert all(c["sources"] and all(s["file"] for s in c["sources"]) for c in claims)
    direct = [c for c in claims if c["kind"] == "flash" and len(c["sources"]) == 1]
    assert len(direct) > 400 and all(c["verified"] for c in direct)  # each re-read from its own cell


def test_two_clean_runs_agree(golden, inputs, tmp_path):
    """SPEC §1.18: same inputs, clean folder, identical PDF bytes and identical manifest."""
    review, folder, state = golden
    pipeline.start("CPERS", "4Q25", inputs, tmp_path)
    again = pipeline.run_dir(tmp_path, "CPERS", "4Q25")
    for name in (review["pdf"], "manifest.json", "draft.json", "inventory.json"):
        assert (again / name).read_bytes() == (folder / name).read_bytes(), name


def test_review_gate_and_final_pdf(inputs, tmp_path):
    pipeline.start("CPERS", "4Q25", inputs, tmp_path)
    out = pipeline.run_dir(tmp_path, "CPERS", "4Q25")
    assert pipeline.review_action(out, {"action": "finalize", "by": ""})["status"] == "draft"  # nobody to hold accountable
    block = next(b for b in Draft.from_json(pipeline.state_of(out)["draft"]).blocks() if not b.slot and b.kind == "p")
    refused = pipeline.review_action(out, {"action": "edit", "block": block.id, "text": "NAV was $1", "by": "R"})
    assert "refused" in refused["history"][-1]["result"]  # flash-derived text cannot be overwritten
    slot = next(b for b in Draft.from_json(pipeline.state_of(out)["draft"]).blocks() if b.slot)
    for unsupported in ("Occupancy reached 97%.", "The asset in Tulsa was sold."):  # a figure or a name with no source
        refused = pipeline.review_action(out, {"action": "edit", "block": slot.id, "text": unsupported, "by": "R"})
        assert "sources do not state" in refused["history"][-1]["result"]
    before = pipeline.state_of(out)["draft"]
    assert pipeline.review_action(out, {"action": "edit", "block": slot.id, "text": "Commentary will follow.", "by": "R"})["can_finalize"]
    edited = pipeline.state_of(out)["draft"]
    undone = pipeline.review_action(out, {"action": "undo", "by": "R"})  # undo restores the draft; the history keeps both
    assert pipeline.state_of(out)["draft"] == before and undone["can_redo"] and not undone["can_undo"]
    assert [h.get("undone", False) for h in undone["history"][-2:]] == [True, False]
    assert pipeline.review_action(out, {"action": "redo", "by": "R"})["can_finalize"] and pipeline.state_of(out)["draft"] == edited
    assert "nothing to redo" in pipeline.review_action(out, {"action": "redo", "by": "R"})["history"][-1]["result"]
    final = pipeline.review_action(out, {"action": "finalize", "by": "R"})
    assert final["status"] == "final" and "DRAFT" not in _text(out, final)


def test_computed_and_committee_log_figures_are_recomputed_from_their_cells(inputs, tmp_path):
    pipeline.start("CPERS", "4Q25", inputs, tmp_path)
    draft = Draft.from_json(pipeline.state_of(pipeline.run_dir(tmp_path, "CPERS", "4Q25"))["draft"])
    schedule = next(b.rows for b in draft.blocks() if b.rows and b.rows[0][0] == "Investment")
    labels = [plain_text(r[0]) for r in schedule]  # each sleeve's subtotal follows its own funds, as in the flash
    assert labels.index("Strategic Investments") < labels.index("Tidewater Distressed Realty Fund") < labels.index("Tactical Investments")
    derived = [c for c in draft.claims if c.kind in ("computed", "ic_log") and isinstance(c.value, float)]
    assert len(derived) > 40 and all(c.verified for c in derived)
    for text in ("committed or approved", "Redwood Logistics Trust contribution", "Northgate Logistics Partners commitment"):
        claim = next(c for c in derived if c.text == text)
        claim.value += 1  # a figure that no longer follows from its source cells
        assert any(i.code == "source_mismatch" and text in i.message for i in verify.check(draft, None, inputs))
        claim.value -= 1
