"""Inputs the system has not seen: extra files, missing files, bad rows, another quarter, another client.
Each run must end in a draft or a readable failure report, never a traceback, and never an invented figure."""

import io
import json
import re
import shutil

import openpyxl
import pymupdf
import pytest
from pptx import Presentation
from pptx.util import Inches

from pmr import pipeline
from tests.test_narrative import Scripted, _chart


def _edit(path, change):
    wb = openpyxl.load_workbook(path)
    change(wb)
    wb.save(path)


def _relabel(path, swaps):
    def change(wb):
        for ws in wb:
            for row in ws.iter_rows():
                for cell in row:
                    if isinstance(cell.value, str):
                        for old, new in swaps.items():
                            cell.value = cell.value.replace(old, new)
    _edit(path, change)


def _pdf_text(out, review):
    with pymupdf.open(out / review["pdf"]) as doc:
        return " ".join(" ".join(pg.get_text().split()) for pg in doc)


def _manifest(out):
    return json.loads((out / "manifest.json").read_text(encoding="utf-8"))


def _decisions(out):
    inventory = json.loads((out / "inventory.json").read_text(encoding="utf-8"))
    return {f["file"]: f["decision"] for f in inventory["files"]}


@pytest.mark.parametrize("field, replacement", [("Unfunded Commitments", None), ("Contributions", "unknown")])
def test_required_zero_cannot_be_blank_and_optional_flow_cannot_be_text(package, tmp_path, field, replacement):
    def change(wb):
        sheet = wb["FundingStatus(Agg)" if field == "Unfunded Commitments" else "CashActivity(Agg)"]
        header = next(r for r in sheet.iter_rows() if r[0].value == "Investment")
        column = next(c.column for c in header if c.value == field)
        for row in sheet.iter_rows(min_row=header[0].row + 1):
            if row[0].value == "Cornerstone Core Property Fund":
                cell = row[column - 1]
                assert cell.value in (0, None)
                cell.value = replacement
                return
        raise AssertionError("fixture fund not found")

    _edit(package / "flash_4Q25.xlsx", change)
    review = pipeline.start("CPERS", "4Q25", package, tmp_path / "runs")
    assert not review["can_finalize"]
    assert any(i["code"] == "footing" and field in i["message"] and "missing or non-numeric" in i["message"]
               for i in review["issues"])


def test_same_quarter_decks_resolve_by_content_or_surface_conflict(package, tmp_path):
    source = package / "market_outlook_4Q25.pptx"
    alt = package / "z_revised_outlook_4Q25.pptx"
    shutil.copy(source, alt)
    runs = tmp_path / "runs"
    out = pipeline.run_dir(runs, "CPERS", "4Q25")
    pipeline.start("CPERS", "4Q25", package, runs)
    assert _decisions(out)[alt.name] == f"ignored: identical to {source.name}"
    deck = Presentation(alt)
    textbox = deck.slides[0].shapes.add_textbox(Inches(1), Inches(4), Inches(4), Inches(1))
    textbox.text = "Revised house-view outlook"
    deck.save(alt)
    review = pipeline.start("CPERS", "4Q25", package, runs)
    issue = next(i for i in review["issues"] if i["code"] == "deck_ambiguous")
    assert issue["needs_ack"] and not review["can_finalize"] and review["blockers"] == 0
    assert {s["file"] for s in issue["sources"]} == {source.name, alt.name}
    assert all(_decisions(out)[p.name].startswith("ignored: competing") for p in (source, alt))
    assert not any(c["kind"] in {"chart", "deck"} for c in _manifest(out)["claims"])


def test_competing_manager_reports_do_not_supplant_the_flash(package, tmp_path):
    source = package / "manager_reports/redwood_logistics_trust_4Q25.pdf"
    alt = source.with_name("z_revised_redwood_4Q25.pdf")
    with pymupdf.open(source) as doc:
        doc.new_page().insert_text((72, 72), "Revised manager commentary and different NAV")
        doc.save(alt)
    runs = tmp_path / "runs"
    review = pipeline.start("CPERS", "4Q25", package, runs)
    out = pipeline.run_dir(runs, "CPERS", "4Q25")
    issue = next(i for i in review["issues"] if i["code"] == "manager_reports_conflict")
    assert issue["needs_ack"] and not review["can_finalize"]
    paths = {p.relative_to(package).as_posix() for p in (source, alt)}
    assert {s["file"] for s in issue["sources"]} == paths
    assert all(_decisions(out)[p].startswith("ignored: conflicting") for p in paths)
    assert "1,367,036" in _pdf_text(out, review)


def test_allocation_requires_both_closing_figures_and_withholds_a_tie(package, tmp_path):
    source = package / "allocation_history.xlsx"
    alt = package / "z_other_client_allocation.xlsx"
    shutil.copy(source, alt)
    runs = tmp_path / "runs"
    out = pipeline.run_dir(runs, "CPERS", "4Q25")

    def change(wb):
        ws = wb.active
        ws.cell(ws.max_row, 2).value += 25

    _edit(alt, change)
    pipeline.start("CPERS", "4Q25", package, runs)
    assert _decisions(out)[source.name].startswith("used as allocation")
    assert _decisions(out)[alt.name].startswith("ignored:")
    assert any(c["text"].startswith("allocation history:") and c["sources"][0]["file"] == source.name
               for c in _manifest(out)["claims"])

    shutil.copy(source, alt)
    _edit(alt, lambda wb: setattr(wb.active["B2"], "value", wb.active["B2"].value + 25))
    review = pipeline.start("CPERS", "4Q25", package, runs)
    issue = next(i for i in review["issues"] if i["code"] == "allocation_ambiguous")
    assert issue["needs_ack"] and not review["can_finalize"]
    assert {s["file"] for s in issue["sources"]} == {source.name, alt.name}
    assert not any(c["text"].startswith("allocation history:") for c in _manifest(out)["claims"])


def test_two_hundred_irrelevant_files_change_nothing(golden, package, tmp_path):
    review, folder, _ = golden
    for i in range(70):
        (package / f"notes_{i}.txt").write_text("flash 4Q25 CPERS")
        shutil.copy(package / "flash_3Q25.xlsx", package / f"archive_flash_{i}.xlsx")
        shutil.copy(package / "manager_reports" / "kestrel_us_real_estate_fund_4Q25.pdf", package / "manager_reports" / f"old_{i}_3Q25.pdf")
    (package / "corrupt.xlsx").write_bytes(b"not a workbook")
    again = pipeline.start("CPERS", "4Q25", package, tmp_path / "runs")
    out = pipeline.run_dir(tmp_path / "runs", "CPERS", "4Q25")
    assert again["blockers"] == 0 and (out / again["pdf"]).read_bytes() == (folder / review["pdf"]).read_bytes()
    assert _manifest(out)["claims"] == _manifest(folder)["claims"]


def test_missing_prior_report_is_a_blocker_but_the_draft_is_still_produced(package, tmp_path):
    (package / "prior_pmr_3Q25.pdf").unlink()
    review = pipeline.start("CPERS", "4Q25", package, tmp_path / "runs")
    out = pipeline.run_dir(tmp_path / "runs", "CPERS", "4Q25")
    assert review["status"] == "draft" and review["blockers"] >= 1 and not review["can_finalize"]
    assert "$436.1M" in _pdf_text(out, review)  # flash figures do not depend on the prior report
    assert pipeline.act(out, {"action": "finalize", "by": "R"})["status"] == "draft"  # a blocker cannot be approved away


def test_finalization_refuses_a_source_changed_after_review(package, tmp_path):
    review = pipeline.start("CPERS", "4Q25", package, tmp_path / "runs")
    assert review["can_finalize"]
    out = pipeline.run_dir(tmp_path / "runs", "CPERS", "4Q25")
    # A change to a PDF would escape the verifier's direct workbook cell re-read.
    (package / "prior_pmr_3Q25.pdf").unlink()
    result = pipeline.act(out, {"action": "finalize", "by": "Test Reviewer"})
    assert result["status"] == "draft" and result["pdf"] == review["pdf"] and not result["can_finalize"]
    assert any(i["code"] == "input_changed" for i in result["issues"])
    assert result["history"][-1]["result"].startswith("refused")
    assert list(out.glob("*.pdf")) == [out / review["pdf"]]


def test_finalization_does_not_publish_a_pdf_that_fails_verification(inputs, tmp_path, monkeypatch):
    from pmr.contracts import Issue

    review = pipeline.start("CPERS", "4Q25", inputs, tmp_path / "runs")
    assert review["can_finalize"]
    out = pipeline.run_dir(tmp_path / "runs", "CPERS", "4Q25")
    monkeypatch.setattr(pipeline.verify, "check", lambda *args: [Issue("blocker", "not_in_output", "Missing figure")])
    result = pipeline.act(out, {"action": "finalize", "by": "Test Reviewer"})
    assert result["status"] == "draft" and result["blockers"] == 1
    assert list(out.glob("*.pdf")) == [out / review["pdf"]]


def test_two_candidate_flashes_or_an_unknown_client_fail_with_a_report(package, tmp_path):
    shutil.copy(package / "flash_4Q25.xlsx", package / "flash_4Q25_final_v2.xlsx")
    review = pipeline.start("CPERS", "4Q25", package, tmp_path / "runs")
    assert review["status"] == "failed" and [i["code"] for i in review["issues"] if i["level"] == "blocker"] == ["flash_duplicate"]
    assert pipeline.start("ZZZZ", "4Q25", package, tmp_path / "runs")["status"] == "failed"
    assert pipeline.start("NWPT", "4Q25", package, tmp_path / "runs")["status"] == "failed"  # that client's flash is an empty stub


def test_unknown_committee_action_is_excluded_and_flagged(package, tmp_path):
    def add(wb):
        ws = wb.worksheets[0]
        ws.append([7999, ws.cell(ws.max_row, 2).value.replace(year=2025, month=12, day=9), "IC", "Commitment", "CPERS",
                   "Larkspur Industrial Fund", "Approve a commitment of up to USD15 million to Larkspur Industrial Fund",
                   None, "A. Reyes", "tabled pending diligence", None])
    _edit(package / "ic_log_2025.xlsx", add)
    review = pipeline.start("CPERS", "4Q25", package, tmp_path / "runs")
    flagged = [i for i in review["issues"] if "Larkspur" in i["message"]]
    assert flagged and flagged[0]["needs_ack"] and not review["can_finalize"]
    text = _pdf_text(pipeline.run_dir(tmp_path / "runs", "CPERS", "4Q25"), review)
    assert "Larkspur" not in text and "$456.8M" in text  # not counted until a person has looked


def test_scanned_manager_report_is_reported_not_guessed(package, tmp_path):
    doc = pymupdf.open()
    doc.new_page()
    doc.save(package / "manager_reports" / "meridian_opportunity_fund_v_4Q25.pdf")
    review = pipeline.start("CPERS", "4Q25", package, tmp_path / "runs")
    assert any(i["code"] == "no_text_layer" for i in review["issues"]) and review["status"] == "draft"


def test_the_next_quarter_runs_without_code_changes(package, tmp_path):
    _relabel(package / "flash_4Q25.xlsx", {"Fourth Quarter 2025": "First Quarter 2026"})
    (package / "flash_4Q25.xlsx").rename(package / "march_flash.xlsx")
    review = pipeline.start("CPERS", "1Q26", package, tmp_path / "runs")
    codes = {i["code"] for i in review["issues"]}
    assert review["status"] == "draft" and {"prior_not_adjacent", "deck_missing"} <= codes
    text = _pdf_text(pipeline.run_dir(tmp_path / "runs", "CPERS", "1Q26"), review)
    assert "First Quarter 2026" in text and "No new commitments were approved for CPERS during the Quarter" in text
    assert "Fourth Quarter 2025" not in text


def test_another_client_gets_no_trace_of_this_one(package, tmp_path):
    name = "Harbor County Employees' Retirement Fund"
    _relabel(package / "flash_4Q25.xlsx", {"Cascadia Public Employees' Retirement System": name, "CPERS": "HCERF"})
    review = pipeline.start(name, "4Q25", package, tmp_path / "runs")
    out = pipeline.run_dir(tmp_path / "runs", name, "4Q25")
    text = _pdf_text(out, review)
    assert review["status"] == "draft" and "prior_missing" in {i["code"] for i in review["issues"]}  # the only prior is CPERS's
    assert name in text and "HCERF Custom Benchmark" in text and not re.search("CPERS|Cascadia", text)


def test_full_run_with_models_grounds_and_gates_the_narrative(monkeypatch, inputs, package, tmp_path):
    """End to end with a scripted model: prose is traced sentence by sentence, chart values wait for a person."""
    def answers(purpose, provider, parts, n):
        if purpose.startswith("read chart"):
            return _chart(7.7)
        if purpose.endswith("judge"):
            return {"verdicts": [{"index": i, "supported": True, "reason": "stated"} for i in range(5)]}
        lines = re.findall(r"^\[(e\d+)\] (.*)$", parts[1], flags=re.M)
        eid, passage = next(((i, t) for i, t in lines if "estimated from the axis" in t), lines[3])
        return {"sentences": [{"text": f"As reported, approximately: {passage}", "evidence": [eid], "starts_paragraph": False}]}

    live_factory = pipeline.LLM
    monkeypatch.setattr(pipeline, "LLM", lambda cache, models: Scripted(tmp_path, answers))
    review = pipeline.start("CPERS", "4Q25", inputs, tmp_path / "runs")
    out = pipeline.run_dir(tmp_path / "runs", "CPERS", "4Q25")
    assert review["blockers"] == 0 and review["awaiting_confirmation"] >= 1 and not review["can_finalize"]
    claims = _manifest(out)["claims"]
    chart = [c for c in claims if c["kind"] == "chart"]
    assert chart and chart[0]["sources"][0]["slide"] and chart[0]["page"]  # slide in, page out
    assert all(c["value"] is not None and c["verified"] is None for c in chart)  # numeric claims await human confirmation
    assert any(i["code"] == "narrative_withheld" and i["section"] == "Market Update" for i in review["issues"])
    assert any(c["kind"] == "manager_report" and c["sources"][0]["page"] == 1 for c in claims)
    evidence = out / "chart-evidence.json"
    from pmr.review_app import create_app

    client = create_app(inputs, out.parent).test_client()
    assert client.get("/chart-evidence?run=CPERS_4Q25").data == evidence.read_bytes()
    with pytest.raises(ValueError, match="different --out"):
        pipeline.start("CPERS", "4Q25", inputs, out.parent, chart_replay=evidence)
    monkeypatch.setattr(pipeline, "LLM", live_factory)  # no configured model and no cached scripted answers
    deck = package / "market_outlook_4Q25.pptx"
    relocated = deck.rename(package / "relocated-outlook.pptx")
    replay_root = tmp_path / "replay"
    replay = pipeline.start("CPERS", "4Q25", package, replay_root, chart_replay=evidence)
    replay_out = pipeline.run_dir(replay_root, "CPERS", "4Q25")
    replay_chart = [c for c in _manifest(replay_out)["claims"] if c["kind"] == "chart"]
    identity = lambda c: (c["text"], c["value"], c["display"], c["sources"][0]["slide"])  # noqa: E731
    assert list(map(identity, replay_chart)) == list(map(identity, chart))
    assert {c["sources"][0]["file"] for c in replay_chart} == {relocated.name}
    assert replay["blockers"] == 0 and replay["awaiting_confirmation"] == review["awaiting_confirmation"]
    assert json.loads((replay_out / "run.json").read_text())["models"]["calls"] == 0
    chart_client = create_app(package, replay_root).test_client()
    claim = replay_chart[0]
    image_url = f"/chart-image?run=CPERS_4Q25&claim={claim['id']}"
    image = chart_client.get(image_url)
    assert image.status_code == 200 and image.mimetype == "image/png"
    by = "Test Reviewer"
    issue = next(i for i in replay["issues"] if i["code"] == "chart_value" and i["sources"][0]["slide"] == claim["sources"][0]["slide"])
    acknowledged = pipeline.act(replay_out, {"action": "ack", "issue": issue["id"], "by": by})
    assert acknowledged["awaiting_confirmation"] == replay["awaiting_confirmation"] - 1
    snapshot = (replay_out / "chart-evidence.json").read_bytes()
    response = chart_client.post("/api/act?run=CPERS_4Q25", json={
        "action": "correct_chart", "claim": claim["id"], "value": "7.2", "by": by, "reason": "Read against source plot."})
    after = response.get_json()
    assert after["claims"][claim["id"]]["display"] == "7.2%"
    assert after["review"]["awaiting_confirmation"] == replay["awaiting_confirmation"]
    assert after["review"]["blockers"] == 0 and not after["review"]["can_finalize"]
    manifest = _manifest(replay_out)
    audit = manifest["chart_corrections"][0]
    assert audit["before"]["value"] == claim["value"] and audit["after"]["value"] == 7.2 and audit["by"] == by and audit["reason"]
    assert (replay_out / "chart-evidence.json").read_bytes() == snapshot
    assert "7.2%" in _pdf_text(replay_out, after["review"])
    with relocated.open("ab") as stream:
        stream.write(b"changed deck bytes")
    assert chart_client.get(image_url).status_code == 409
    invalid = pipeline.start("CPERS", "4Q25", package, replay_root, chart_replay=evidence)
    assert any(i["code"] == "chart_replay_invalid" for i in invalid["issues"]) and not invalid["can_finalize"]
    assert not (replay_out / "chart-evidence.json").exists()
    for issue in [i for i in review["issues"] if i["needs_ack"]]:
        review = pipeline.act(out, {"action": "ack", "issue": issue["id"], "by": "R"})
    assert review["can_finalize"]


def test_a_renamed_column_blocks_instead_of_printing_na(package, tmp_path):
    _relabel(package / "flash_4Q25.xlsx", {"NET IRR": "IRR (net of fees)"})
    review = pipeline.start("CPERS", "4Q25", package, tmp_path / "runs")
    missing = [i for i in review["issues"] if i["code"] == "figure_missing"]
    assert missing and all(i["level"] == "blocker" for i in missing) and not review["can_finalize"]
    assert review["status"] == "draft"  # the reviewer still gets a draft showing exactly what is missing


def test_its_own_report_reads_back_as_next_quarters_prior(golden, inputs):
    """Next quarter the prior report is one this system wrote: its standing text and limits must survive the trip."""
    from pmr import prior_report
    review, folder, _ = golden
    theirs = prior_report.load(inputs / "prior_pmr_3Q25.pdf", "a.pdf")
    ours = prior_report.load(folder / review["pdf"], "b.pdf")
    values = lambda figs: [f.value for f in figs]  # noqa: E731
    assert (ours.client_code, ours.client_name) == (theirs.client_code, theirs.client_name)
    assert values(ours.intro) == values(theirs.intro) and ours.objective.value == theirs.objective.value
    assert values(ours.managers) == values(theirs.managers) and ours.disclosure.value == theirs.disclosure.value
    assert [(g.kind, g.limits, g.sleeve_order) for g in ours.guidelines] == [(g.kind, g.limits, g.sleeve_order) for g in theirs.guidelines]
    assert ours.allocation_range.value == theirs.allocation_range.value and ours.contents == theirs.contents


def test_a_quarter_with_no_open_approvals_can_still_be_finalized(package, tmp_path):
    def close_out(wb):
        ws = wb.worksheets[0]
        for row in ws.iter_rows(min_row=2):
            if row[4].value == "CPERS" and row[9].value == "approved":
                row[9].value = "deferred"
    _edit(package / "ic_log_2025.xlsx", close_out)
    review = pipeline.start("CPERS", "4Q25", package, tmp_path / "runs")
    assert review["blockers"] == 0, [i["message"] for i in review["issues"] if i["level"] == "blocker"]


def test_figures_are_looked_for_on_their_own_page(golden):
    review, folder, _ = golden
    claims = _manifest(folder)["claims"]
    assert next(c["page"] for c in claims if c["text"] == "open approvals") == 3  # not the "2" in "2025" on the cover
    assert all(c["page"] >= 11 for c in claims if c["section"].startswith("Appendix"))


def test_a_longer_performance_summary_does_not_hide_the_fund_table(package, tmp_path):
    """Found on a published report: several index rows sit above the fund table, pushing it down the sheet."""
    def change(wb):
        ws = wb["FundingStatus(Agg)"]
        ws.insert_rows(10, amount=8)
        for r in range(10, 16):
            ws.cell(r, 1, f"Index {r}")
            ws.cell(r, 2, 1.0)
    _edit(package / "flash_4Q25.xlsx", change)
    review = pipeline.start("CPERS", "4Q25", package, tmp_path / "runs")
    assert review["blockers"] == 0  # as on the untouched package
    assert "$436.1M" in _pdf_text(pipeline.run_dir(tmp_path / "runs", "CPERS", "4Q25"), review)


def test_prior_report_in_another_house_style(tmp_path):
    """Found on a published report: other defined terms come before the client's, and the range is '6.0%-10.0%'."""
    from pmr import prior_report, report
    doc = pymupdf.open()
    for text in ("Lakeshore Employees' Retirement System\nPerformance Measurement Report\nFirst Quarter 2026",
                 "Value-Add: potential to increase Net Operating Income (“NOI”) through improvements.\n\n"
                 "LERS has a target allocation of 8% with an allowable range of 6.0%-10.0%.",
                 "Thank you"):
        doc.new_page().insert_text((72, 72), text)
    doc.save(tmp_path / "prior.pdf")
    prior = prior_report.load(tmp_path / "prior.pdf", "prior.pdf")
    assert prior.client_code is None and prior.intro == []  # "NOI" is not the client
    assert prior.allocation_range.value == (6.0, 10.0)
    titles = {"sleeve_titles": {"Tactical": "Tactical and Special Situations Portfolio"}}
    assert [report.sleeve_title(n, titles) for n in ("Value Added Portfolio", "Core Commingled Funds", "Tactical Investments")] == \
        ["Value Added Portfolio", "Core Portfolio", "Tactical and Special Situations Portfolio"]


def test_a_blank_fee_counts_as_zero_when_the_row_still_foots(package, tmp_path):
    def change(wb):
        sheet = wb["CashActivity(Agg)"]
        header = next(r for r in sheet.iter_rows() if r[0].value == "Investment")
        col = {c.value: c.column - 1 for c in header if c.value}
        rows = [r for r in sheet.iter_rows(min_row=header[0].row + 1) if isinstance(r[col["Manager Fees"]].value, (int, float))]
        fee = next(r for r in rows if r[0].value == "Cornerstone Core Property Fund")[col["Manager Fees"]].value
        for r in rows:  # the fee is netted in appreciation instead, so the fund, its sleeve and the totals still foot
            if r[0].value == "Cornerstone Core Property Fund":
                r[col["Manager Fees"]].value = None
            elif r[0].value in ("Strategic Investments", "Vectera Initiated Investments") or str(r[0].value).endswith("Portfolio"):
                r[col["Manager Fees"]].value -= fee
            else:
                continue
            r[col["Appreciation"]].value -= fee

    _edit(package / "flash_4Q25.xlsx", change)
    review = pipeline.start("CPERS", "4Q25", package, tmp_path / "runs")
    assert review["blockers"] == 0, [i["message"] for i in review["issues"] if i["level"] == "blocker"]


def test_a_deck_is_recognised_by_its_file_name_when_its_slides_do_not_say(package, tmp_path):
    from pptx import Presentation
    deck = package / "market_outlook_4Q25.pptx"
    prs = Presentation(deck)
    for slide in prs.slides:
        for shape in slide.shapes:
            if shape.has_text_frame:
                for run in (r for p in shape.text_frame.paragraphs for r in p.runs):
                    run.text = re.sub("(?i)outlook|house view|market update", "briefing", run.text)
    prs.save(deck)
    pipeline.start("CPERS", "4Q25", package, tmp_path / "runs")
    assert _decisions(pipeline.run_dir(tmp_path / "runs", "CPERS", "4Q25"))[deck.name].startswith("used")


def test_guideline_limits_written_as_sentences_are_read_and_put_to_the_reviewer(tmp_path):
    from pmr import prior_report
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Performance Measurement Report\nFirst Quarter 2026")
    doc.new_page().insert_textbox((72, 72, 540, 400), (
        "Exposure to any one property type may not exceed 40% of the Portfolio. International exposure was 28.1%, well "
        "within the 35% limit. Leverage is limited to 50% for the Core portfolio and 75% for the Tactical portfolio. "
        "The loan-to-value ratio of the Portfolio was 42.6% at Quarter-end."))
    doc.new_page().insert_text((72, 72), "Disclosure")
    doc.save(tmp_path / "prior.pdf")
    prior = prior_report.load(tmp_path / "prior.pdf", "prior.pdf")
    read = {g.kind: (g.limits, g.sleeve_order, g.limit_text) for g in prior.guidelines}
    assert read == {"sector": ([40.0], [], "Maximum 40%"), "ex_us": ([35.0], [], "Maximum 35%"),
                    "ltv": ([50.0, 75.0], ["core", "tactical"], "Maximum 50% Core / 75% Tactical")}
    flagged = [i for i in prior.issues if i.code.startswith("limit_from_prose_")]
    assert len(flagged) == 3 and all(i.needs_ack and i.sources[0].page == 2 for i in flagged)
    assert not any(i.level == "blocker" for i in prior.issues)


def test_a_scanned_manager_report_is_transcribed_for_wording_only_and_put_to_the_reviewer(monkeypatch, package, tmp_path):
    report = package / "manager_reports" / "redwood_logistics_trust_4Q25.pdf"
    with pymupdf.open(report) as original:
        text = original[0].get_text()
        picture = original[0].get_pixmap(dpi=60).tobytes("png")
    scan = pymupdf.open()
    scan.new_page().insert_image(scan[0].rect, stream=picture)  # the same page as a picture: no text layer
    scan.save(report)

    def answers(purpose, provider, parts, n):
        if purpose.startswith("transcribe scan"):
            return {"text": text}
        if purpose.startswith("read chart"):
            return None
        if purpose.endswith("judge"):
            return {"verdicts": [{"index": i, "supported": True, "reason": "stated"} for i in range(5)]}
        lines = re.findall(r"^\[(e\d+)\] (.*)$", parts[1], flags=re.M)
        return {"sentences": [{"text": "The manager described leasing progress.", "evidence": [lines[0][0]], "starts_paragraph": False},
                              {"text": "Occupancy reached 97%.", "evidence": [lines[0][0]], "starts_paragraph": False}]}

    monkeypatch.setattr(pipeline, "LLM", lambda cache, models: Scripted(tmp_path, answers))
    review = pipeline.start("CPERS", "4Q25", package, tmp_path / "runs")
    out = pipeline.run_dir(tmp_path / "runs", "CPERS", "4Q25")
    flag = next(i for i in review["issues"] if i["code"] == "scan_transcribed")
    assert flag["needs_ack"] and "Redwood" in flag["message"] and not any(i["code"] == "no_text_layer" for i in review["issues"])
    assert "transcribed by a model" in _decisions(out)[f"manager_reports/{report.name}"]
    from_scan = [c for c in _manifest(out)["claims"] if any(s["file"].endswith(report.name) for s in c["sources"])]
    assert [c["display"] for c in from_scan] == ["The manager described leasing progress."]  # the figure was refused
    assert "transcribed by a model" in from_scan[0]["sources"][0]["note"]


def test_a_deck_exported_to_pdf_has_its_vector_charts_read_from_the_rendered_page(monkeypatch, package, tmp_path):
    from reportlab.lib.pagesizes import landscape, letter
    from reportlab.pdfgen.canvas import Canvas
    (package / "market_outlook_4Q25.pptx").unlink()
    pdf = Canvas(str(package / "market_outlook_4Q25.pdf"), pagesize=landscape(letter))
    pdf.drawString(72, 500, "Real Estate Market Outlook")
    pdf.drawString(72, 470, "Office values remain under pressure.")
    pdf.showPage()
    pdf.drawString(72, 500, "Office cap rates")
    for i in range(10):  # a bar chart drawn as vectors: no picture in the file
        pdf.rect(100 + 40 * i, 100, 25, 30 + 20 * i, fill=1)
    pdf.save()

    def answers(purpose, provider, parts, n):
        if purpose.startswith("read chart"):
            return _chart(7.7)
        if purpose.endswith("judge"):
            return {"verdicts": [{"index": 0, "supported": True, "reason": "stated"}]}
        eid = re.search(r"^\[(e\d+)\]", parts[1], flags=re.M)[1]
        return {"sentences": [{"text": "The adviser described the period.", "evidence": [eid], "starts_paragraph": False}]}

    monkeypatch.setattr(pipeline, "LLM", lambda cache, models: Scripted(tmp_path, answers))
    review = pipeline.start("CPERS", "4Q25", package, tmp_path / "runs")
    out = pipeline.run_dir(tmp_path / "runs", "CPERS", "4Q25")
    assert review["blockers"] == 0 and _decisions(out)["market_outlook_4Q25.pdf"] == "used as deck"
    chart = [c for c in _manifest(out)["claims"] if c["kind"] == "chart"]
    assert chart and all(c["sources"][0]["slide"] == 2 for c in chart)  # page 2 holds the drawing; page 1 is text only
    from pmr.review_app import create_app
    image = create_app(package, out.parent).test_client().get(f"/chart-image?run=CPERS_4Q25&claim={chart[0]['id']}")
    assert image.status_code == 200 and image.data.startswith(b"\x89PNG")


def test_a_limit_stated_as_a_formula_is_not_reduced_to_its_first_figure(tmp_path):
    from pmr import prior_report
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Performance Measurement Report\nFirst Quarter 2026")
    doc.new_page().insert_textbox((72, 72, 540, 400), (
        "Exposure to each property type is limited to the greater of 40% or the index weight plus 10%, except the "
        "Other sector which has a maximum limit of 25%."))
    doc.new_page().insert_text((72, 72), "Disclosure")
    doc.save(tmp_path / "prior.pdf")
    prior = prior_report.load(tmp_path / "prior.pdf", "prior.pdf")
    assert prior.guideline("sector") is None
    assert {"limit_formula_sector", "limit_missing_sector"} <= {i.code for i in prior.issues}


def test_native_charts_are_read_from_their_own_data_and_grouped_pictures_are_found(package, tmp_path):
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE
    from pmr import documents, narrative
    deck = package / "market_outlook_4Q25.pptx"
    prs = Presentation(deck)
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    data = CategoryChartData(number_format="0.0%")
    data.categories = ["1-Yr", "3-Yr", "5-Yr"]
    data.add_series("Office", (0.047, -0.021, 0.013))
    frame = slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1), Inches(1), Inches(6), Inches(4), data)
    frame.chart.value_axis.tick_labels.number_format = "0.0%"
    frame.chart.value_axis.tick_labels.number_format_is_linked = False
    frame.chart.has_title = True
    frame.chart.chart_title.text_frame.text = "Office total return"
    picture = next(sh for s in prs.slides for sh in s.shapes if sh.shape_type == 13)
    group = slide.shapes.add_group_shape()
    group.shapes.add_picture(io.BytesIO(picture.image.blob), Inches(1), Inches(5))
    prs.save(deck)

    last = documents.read_deck(deck)[-1]
    assert len(last.images) == 1  # the picture inside the group
    points = [(e.point.series, e.point.label, e.point.value, e.point.unit) for e in narrative.chart_data([last], deck.name)]
    assert points == [("Office", "1-Yr", 4.7, "%"), ("Office", "3-Yr", -2.1, "%"), ("Office", "5-Yr", 1.3, "%")]

    monkey = pytest.MonkeyPatch()
    monkey.delenv("ANTHROPIC_API_KEY", raising=False)
    monkey.delenv("OPENAI_API_KEY", raising=False)
    try:  # no model at all: the stored numbers still reach the market table, each awaiting a named confirmation
        review = pipeline.start("CPERS", "4Q25", package, tmp_path / "runs")
    finally:
        monkey.undo()
    chart = [c for c in _manifest(pipeline.run_dir(tmp_path / "runs", "CPERS", "4Q25"))["claims"] if c["kind"] == "chart"]
    assert [c["display"] for c in chart] == ["4.7%", "-2.1%", "1.3%"] and "embedded data" in chart[0]["sources"][0]["note"]
    assert review["blockers"] == 0 and any(i["code"] == "chart_value" and i["needs_ack"] for i in review["issues"])
