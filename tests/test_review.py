"""The review page's data and the assistant's tools, without a browser or a model."""

from pmr import assistant, pipeline
from pmr.review_app import create_app


def test_page_data_actions_and_pdf(inputs, tmp_path):
    client = create_app(inputs, tmp_path).test_client()
    assert client.post("/api/run", json={"client": "CPERS", "quarter": "bad"}).status_code == 400
    view = client.post("/api/run", json={"client": "CPERS", "quarter": "4q25"}).get_json()
    assert view["run"] == "CPERS_4Q25" and view["review"]["can_finalize"] and len(view["sections"]) == 14
    tactical = next(s for s in view["sections"] if s["title"].startswith("Tactical"))
    assert tactical["status"] == "warning"  # Meridian has no manager report
    figure = next(c for c in view["claims"].values() if c["kind"] == "flash")
    assert figure["verified"] and "flash_4Q25.xlsx" in figure["sources"][0]
    assert client.get("/api/view?run=../etc").status_code == 404  # only run folders can be opened
    assert client.get("/pdf?run=CPERS_4Q25").data[:4] == b"%PDF"
    done = client.post("/api/act?run=CPERS_4Q25", json={"action": "finalize", "by": "R"}).get_json()
    assert done["review"]["status"] == "final" and "<html" in client.get("/").get_data(as_text=True)


def test_assistant_tools_trace_figures_and_cannot_touch_flash_text(golden, inputs):
    review, folder, state = golden
    desk = assistant.Desk(folder, inputs)
    traced = desk.explain_figure("$456.8M")["figures"][0]
    assert traced["formula"] == "flash committed total + open approvals" and any("ic_log_2025.xlsx" in s for s in traced["sources"])
    assert "Gateway Logistics Center" in desk.search_sources("Gateway lease-up occupancy")["passages"][0]["text"]
    data_block = desk.find_in_report("total gross return")["passages"][0]
    assert not data_block["editable"] and not desk.propose_edit(data_block["block"], "NAV was $1", "test")["ok"]
    slot = next(b for b in desk.draft.blocks() if b.slot)
    assert desk.propose_edit(slot.id, "New wording.", "clearer")["ok"] and desk.proposals[0]["block"] == slot.id
    assert {t["name"] for t in assistant.TOOLS}.isdisjoint({"ack", "finalize", "confirm"})  # approval is not delegable
    assert "error" in desk.call("finalize", {})
    assert pipeline.state_of(folder)["draft"] == state["draft"]  # nothing the assistant did changed the run
    assert "ANTHROPIC_API_KEY" in assistant.answer(folder, inputs, "hello", [])["answer"]
