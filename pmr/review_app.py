"""The review page: a local web page over the same pipeline the command line drives.

Client and quarter are the only inputs. The page shows the draft section by section with every figure
linked to its source, the open issues split into blockers and warnings, and a Finalize button that
stays locked until the blockers are gone and every item needing confirmation has a name against it.
"""

from __future__ import annotations

import webbrowser
from html import escape
from pathlib import Path

from flask import Flask, abort, jsonify, request, send_file

from . import assistant, pipeline
from .report import MARKER, Draft

ORIGIN = {"data": "Data", "prior": "Prior report", "template": "Standing text", "ai": "AI, checked", "reviewer": "Reviewer"}


def _html(text: str) -> str:
    safe = escape(text, quote=False).replace("&lt;b&gt;", "<b>").replace("&lt;/b&gt;", "</b>").replace("\n\n", "<br><br>")
    return MARKER.sub(r'<span class="fig" data-c="\1">\2</span>', safe)


def view(out: Path) -> dict:
    """Everything the page draws, from the run's checkpoint."""
    state = pipeline.state_of(out)
    review = pipeline.review_state(state)
    if "draft" not in state:
        return {"run": out.name, "review": review, "sections": [], "claims": {}}
    draft = Draft.from_json(state["draft"])
    sections = []
    for s in draft.sections:
        mine = [i for i in review["issues"] if i["section"] == s.title]
        status = "blocker" if any(i["level"] == "blocker" for i in mine) else \
            "confirm" if any(i["needs_ack"] and not i["ack"] for i in mine) else \
            "warning" if mine or any(b.status != "ok" for b in s.blocks) else "ok"
        sections.append({"title": s.title, "level": s.level, "status": status, "blocks": [
            {"id": b.id, "kind": b.kind, "html": _html(b.text), "origin": ORIGIN.get(b.origin, b.origin), "status": b.status,
             "editable": bool(b.slot), "rows": [[_html(c) for c in r] for r in (b.rows or [])],
             "chart": b.data.get("title") if b.kind == "chart" else None} for b in s.blocks]})
    claims = {c.id: {"what": c.text, "kind": c.kind, "formula": c.formula, "verified": c.verified, "page": c.page,
                     "sources": [s.locator() for s in c.sources]} for c in draft.claims}
    return {"run": out.name, "review": review, "sections": sections, "claims": claims}


def create_app(inputs: Path, out_root: Path) -> Flask:
    app = Flask(__name__)

    def run_folder() -> Path:
        name = request.args.get("run", "")
        if name not in {p.name for p in out_root.glob("*") if (p / "checkpoint.sqlite").exists()}:
            abort(404)
        return out_root / name

    @app.get("/")
    def page():
        return (Path(__file__).parent / "review.html").read_text(encoding="utf-8")

    @app.get("/api/runs")
    def runs():
        return jsonify(sorted(p.parent.name for p in out_root.glob("*/checkpoint.sqlite")))

    @app.post("/api/run")
    def run():
        body = request.get_json()
        try:
            pipeline.start(body["client"].strip(), body["quarter"].strip(), inputs, out_root)
        except ValueError:
            return jsonify({"error": "Give the quarter as, for example, 4Q25."}), 400
        return jsonify(view(pipeline.run_dir(out_root, body["client"].strip(), body["quarter"].strip().upper())))

    @app.get("/api/view")
    def get_view():
        return jsonify(view(run_folder()))

    @app.post("/api/act")
    def act():
        out = run_folder()
        pipeline.act(out, request.get_json())
        return jsonify(view(out))

    @app.post("/api/ask")
    def ask():
        body = request.get_json()
        return jsonify(assistant.answer(run_folder(), inputs, body["question"], body.get("history", [])))

    @app.get("/pdf")
    def pdf():
        out = run_folder()
        name = pipeline.status(out)["pdf"] or abort(404)
        return send_file((out / name).resolve(), mimetype="application/pdf")

    return app


def serve(inputs: Path, out_root: Path, port: int) -> int:
    out_root.mkdir(parents=True, exist_ok=True)
    url = f"http://127.0.0.1:{port}"
    print(f"Review page: {url}  (Ctrl+C to stop)")
    webbrowser.open(url)
    create_app(inputs, out_root).run(host="127.0.0.1", port=port)
    return 0
