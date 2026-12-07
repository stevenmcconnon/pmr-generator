"""Inputs the system has not seen: extra files, missing files, bad rows, another quarter, another client.
Each run must end in a draft or a readable failure report, never a traceback, and never an invented figure."""

import json
import re
import shutil

import openpyxl
import pymupdf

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


def test_full_run_with_models_grounds_and_gates_the_narrative(monkeypatch, inputs, tmp_path):
    """End to end with a scripted model: prose is traced sentence by sentence, chart values wait for a person."""
    def answers(purpose, provider, parts, n):
        if purpose.startswith("read chart"):
            return _chart(7.7)
        if purpose.endswith("judge"):
            return {"verdicts": [{"index": i, "supported": True, "reason": "stated"} for i in range(5)]}
        lines = re.findall(r"^\[(e\d+)\] (.*)$", parts[1], flags=re.M)
        eid, passage = next(((i, t) for i, t in lines if "estimated from the axis" in t), lines[3])
        return {"sentences": [{"text": f"As reported, approximately: {passage}", "evidence": [eid], "starts_paragraph": False}]}

    monkeypatch.setattr(pipeline, "LLM", lambda cache, models: Scripted(tmp_path, answers))
    review = pipeline.start("CPERS", "4Q25", inputs, tmp_path / "runs")
    out = pipeline.run_dir(tmp_path / "runs", "CPERS", "4Q25")
    assert review["blockers"] == 0 and review["awaiting_confirmation"] >= 1 and not review["can_finalize"]
    claims = _manifest(out)["claims"]
    chart = [c for c in claims if c["kind"] == "chart"]
    assert chart and chart[0]["sources"][0]["slide"] and chart[0]["page"]  # slide in, page out
    assert any(c["kind"] == "manager_report" and c["sources"][0]["page"] == 1 for c in claims)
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
