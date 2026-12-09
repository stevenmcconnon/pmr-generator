"""The review page: a local web page over the same pipeline the command line drives.

Client and quarter identify a report. The page shows the draft section by section with every figure
linked to its source, the open issues split into blockers and warnings, and a Finalize button that
stays locked until the blockers are gone and every item needing confirmation has a name against it.
"""

from __future__ import annotations

import json
import socket
import webbrowser
from html import escape
from io import BytesIO
from itertools import count
from pathlib import Path

import pymupdf
from flask import Flask, abort, jsonify, request, send_file

from reportlab.graphics import renderPDF

from . import assistant, discover, pipeline, render, report
from .contracts import Quarter
from .report import MARKER, Draft

ORIGIN = {"data": "Data", "prior": "Prior report", "template": "Fixed wording", "ai": "AI-written, checked",
          "chart": "Chart readings", "reviewer": "Reviewer"}


def _html(text: str) -> str:
    safe = escape(text, quote=False).replace("&lt;b&gt;", "<b>").replace("&lt;/b&gt;", "</b>").replace("\n\n", "<br><br>")
    return MARKER.sub(r'<span class="fig" role="button" tabindex="0" title="Show where this figure comes from" data-c="\1">\2</span>', safe)


def view(out: Path) -> dict:
    """Everything the page draws, from the run's checkpoint."""
    state = pipeline.state_of(out)
    review = pipeline.review_state(state)
    inventory = out / "inventory.json"
    context = {"run": out.name, "review": review, "input_folder": state["inputs"],
               "has_chart_evidence": (out / "chart-evidence.json").is_file(), "chart_colors": report.load_template()["style"]["chart"],
               "files": json.loads(inventory.read_text(encoding="utf-8"))["files"] if inventory.exists() else []}
    if "draft" not in state:
        return {**context, "sections": [], "claims": {}}
    draft = Draft.from_json(state["draft"])
    sections = []
    for s in draft.sections:
        mine = [i for i in review["issues"] if i["section"] == s.title]
        status = "blocker" if any(i["level"] == "blocker" for i in mine) else \
            "confirm" if any(i["needs_ack"] and not i["ack"] for i in mine) else \
            "warning" if mine or any(b.status != "ok" for b in s.blocks) else "ok"
        missing = any(i["code"] in {"document_missing", "deck_missing", "allocation_missing"} for i in mine)
        label = {"blocker": "Blocked", "confirm": "Needs confirmation", "warning": "Review note", "ok": "Ready"}[status]
        if status == "warning" and missing:
            label = "Missing source"
        sections.append({"title": s.title, "level": s.level, "status": status, "label": label,
                         "issues": [i["id"] for i in mine], "blocks": [
            {"id": b.id, "kind": b.kind, "html": _html(b.text), "origin": ORIGIN.get(b.origin, b.origin), "status": b.status,
             "editable": bool(b.slot), "rows": [[_html(c) for c in r] for r in (b.rows or [])],
             "chart": {"type": b.data["type"], "title": b.data["title"], "categories": [MARKER.sub(r"\2", c) for c in b.data["categories"]],
                       "series": [{"name": x["name"], "values": x["values"]} for x in b.data["series"]]} if b.kind == "chart" else None}
            for b in s.blocks]})
    corrections = pipeline._chart_corrections(state)
    claims = {c.id: {"what": c.text, "display": c.display, "value": c.value, "kind": c.kind,
                     "formula": c.formula, "verified": c.verified, "page": c.page,
                     "sources": [s.locator() for s in c.sources],
                     "corrections": [h for h in corrections if h["claim"] == c.id]} for c in draft.claims}
    return {**context, "sections": sections, "claims": claims}


def create_app(inputs: Path, out_root: Path) -> Flask:
    app = Flask(__name__)
    inputs, out_root = inputs.resolve(), out_root.resolve()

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
        return jsonify([p.parent.name for p in sorted(out_root.glob("*/review.json"),
                                                     key=lambda p: p.parent.stat().st_mtime, reverse=True)
                        if (p.parent / "checkpoint.sqlite").exists()])

    @app.get("/api/settings")
    def settings():
        folder = Path(request.args.get("folder", "").strip() or inputs).expanduser()
        return jsonify({"input_folder": str(folder), "packages": discover.packages(folder) if folder.is_dir() else []})

    @app.post("/api/run")
    def run():
        body = request.get_json()
        client = body.get("client", "").strip()
        if not client:
            return jsonify({"error": "Enter a client code or name."}), 400
        try:
            quarter = Quarter.parse(body.get("quarter", "")).code
        except ValueError:
            return jsonify({"error": "Give the quarter as, for example, 4Q25."}), 400
        try:
            folder = Path(body.get("input_folder", "").strip() or inputs).expanduser().resolve(strict=True)
            if not folder.is_dir():
                raise NotADirectoryError
        except (OSError, RuntimeError, ValueError):
            return jsonify({"error": "Enter the path to an existing input folder on this computer."}), 400
        base = pipeline.run_dir(out_root, client, quarter)
        for version in count(1):
            out = base if version == 1 else base.with_name(f"{base.name}.{version}")
            try:
                out.mkdir(parents=True)
            except FileExistsError:
                continue
            break
        pipeline.start_in_folder(client, quarter, folder, out)
        return jsonify(view(out))

    @app.get("/api/view")
    def get_view():
        return jsonify(view(run_folder()))

    @app.post("/api/act")
    def act():
        out = run_folder()
        pipeline.review_action(out, request.get_json())
        return jsonify(view(out))

    @app.post("/api/ask")
    def ask():
        body = request.get_json()
        out = run_folder()
        state = pipeline.state_of(out)
        if "draft" not in state:
            return jsonify({"error": "Generate a draft before asking about the report."}), 400
        return jsonify(assistant.answer(out, Path(state["inputs"]), body["question"], body.get("history", [])))

    @app.get("/pdf")
    def pdf():
        out = run_folder()
        name = pipeline.status(out)["pdf"] or abort(404)
        return send_file((out / name).resolve(), mimetype="application/pdf")

    @app.get("/chart-evidence")
    def chart_evidence():
        path = run_folder() / "chart-evidence.json"
        if not path.is_file():
            abort(404)
        return send_file(path, mimetype="application/json", as_attachment=True)

    @app.get("/chart-image")
    def chart_image():
        state = pipeline.state_of(run_folder())
        claim_id = request.args.get("claim")
        claim = next((c for c in Draft.from_json(state["draft"]).claims if c.id == claim_id and c.kind == "chart"), None) \
            if "draft" in state else None
        if claim is None:
            abort(404)
        try:
            blob, mime = pipeline.chart_image(state, claim)
        except (OSError, ValueError):
            abort(409)
        return send_file(BytesIO(blob), mimetype=mime, max_age=0)

    @app.get("/block-chart")
    def block_chart():
        """One of the report's own charts as a picture, drawn by the code that draws it in the PDF."""
        state = pipeline.state_of(run_folder())
        block = next((b for b in Draft.from_json(state["draft"]).blocks() if b.id == request.args.get("block") and b.kind == "chart"),
                     None) if "draft" in state else None
        if block is None:
            abort(404)
        page = renderPDF.drawToString(render._chart(block, report.load_template()["style"]))
        with pymupdf.open(stream=page, filetype="pdf") as doc:
            return send_file(BytesIO(doc[0].get_pixmap(dpi=160).tobytes("png")), mimetype="image/png", max_age=0)

    return app


def serve(inputs: Path, out_root: Path, port: int) -> int:
    out_root.mkdir(parents=True, exist_ok=True)
    for port in range(port, port + 20):  # another local tool may already hold the port: take the next free one
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", port)) != 0:
                break
    url = f"http://127.0.0.1:{port}"
    print(f"Review page: {url}  (Ctrl+C to stop)")
    webbrowser.open(url)
    create_app(inputs, out_root).run(host="127.0.0.1", port=port)
    return 0
