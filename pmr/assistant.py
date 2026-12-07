"""The review assistant: a reviewer asks about the run in plain words and Claude answers with tools.

It can look things up (where a figure came from, what a source says, what is still open), point the
page at something, and draft a change to a narrative paragraph for the reviewer to apply. It has no
tool that changes a figure, confirms a warning or finalizes the report: those stay with a person.
"""

from __future__ import annotations

import json
from pathlib import Path

import anthropic

from . import documents, pipeline, report, search
from .contracts import Source
from .llm import LLM
from .report import MARKER, Draft, plain_text

MAX_TURNS = 8

SYSTEM = """You help a reviewer at an investment adviser check a draft quarterly Performance Measurement Report before it \
goes to a client. The reviewer is accountable for the report; you help them inspect it.

Use the tools to answer from this run's own records: the draft, the manifest of sources behind every figure, the open \
issues, and the input documents. Do not answer from memory or estimate a figure; if the records do not hold the answer, \
say so. When you mention a figure, give its source locator. When it helps, use `show` to move the page to the section, \
paragraph, figure or issue you are talking about.

You can propose new wording for a narrative paragraph with `propose_edit`; the reviewer decides whether to apply it. \
Figures that come from the flash cannot be changed here: if one is wrong, the fix is in the source file and a new run. \
You cannot confirm warnings, clear blockers or finalize the report, and you should say so plainly if asked.

Write short, plain answers in full sentences."""


def _tool(name: str, description: str, **props: str) -> dict:
    return {"name": name, "description": description, "strict": True, "input_schema": {
        "type": "object", "properties": {k: {"type": "string", "description": v} for k, v in props.items()},
        "required": list(props), "additionalProperties": False}}


TOOLS = [
    _tool("explain_figure", "Trace a figure or sentence in the report to its source: the file and cell, page or slide, the "
          "formula if it was computed, and whether it was re-checked. Search by the figure as printed or by what it describes.",
          query="the figure as printed (e.g. '$436.1M') or words describing it (e.g. 'Redwood contribution')"),
    _tool("find_in_report", "Find paragraphs and table rows of the draft that contain the given words.", query="words to look for"),
    _tool("search_sources", "Search the input documents (manager reports, strategy documents, the outlook deck, the prior "
          "report) for passages about a topic. Returns passages with their file and page or slide.", query="what to look for"),
    _tool("list_issues", "List every blocker and warning on this run, and whether each has been confirmed.", scope="'open' or 'all'"),
    _tool("show", "Move the reviewer's page to one item and highlight it.", kind="section | block | claim | issue",
          id="the section title, or the block, claim or issue id"),
    _tool("propose_edit", "Propose replacement wording for one narrative paragraph. Nothing changes until the reviewer applies it.",
          block="the block id of the paragraph", text="the full replacement paragraph", reason="why, in one sentence"),
]


class Desk:
    """The tools, over one run's records."""

    def __init__(self, out: Path, inputs: Path) -> None:
        state = pipeline.state_of(out)
        self.draft, self.review, self.inputs, self.out = Draft.from_json(state["draft"]), pipeline.review_state(state), inputs, out
        self.ui: list[dict] = []
        self.proposals: list[dict] = []

    def explain_figure(self, query: str) -> dict:
        words = query.lower().split()
        hits = [c for c in self.draft.claims if query.lower() in c.display.lower()] or \
               [c for c in self.draft.claims if all(w in f"{c.text} {c.display} {c.section}".lower() for w in words)]
        return {"matches": len(hits), "figures": [
            {"id": c.id, "section": c.section, "printed": c.display[:300], "describes": c.text[:300], "kind": c.kind,
             "formula": c.formula, "sources": [s.locator() for s in c.sources][:8], "rechecked_against_source": c.verified,
             "output_page": c.page} for c in hits[:8]]}

    def find_in_report(self, query: str) -> dict:
        words, out = query.lower().split(), []
        for s in self.draft.sections:
            for b in s.blocks:
                rows = [" | ".join(plain_text(x) for x in r) for r in (b.rows or [])]
                for text in [plain_text(b.text)] + rows:
                    if text and all(w in text.lower() for w in words):
                        out.append({"section": s.title, "block": b.id, "origin": b.origin, "editable": bool(b.slot), "text": text[:400]})
        return {"matches": len(out), "passages": out[:10]}

    def search_sources(self, query: str) -> dict:
        inventory = json.loads((self.out / "inventory.json").read_text(encoding="utf-8"))["files"]
        chunks = []
        for f in inventory:
            path = self.inputs / f["file"]
            if not f["decision"].startswith("used") or not path.exists():
                continue
            if path.suffix.lower() == ".pdf":
                chunks += [(c.text, c.source.locator()) for c in documents.read_pdf(path, f["file"]).chunks()]
            elif path.suffix.lower() == ".pptx":
                chunks += [(s.text, Source(f["file"], slide=s.number).locator()) for s in documents.read_deck(path)]
        scores = search.bm25([c[0] for c in chunks], query)
        best = sorted(range(len(chunks)), key=lambda i: -scores[i])[:6]
        return {"passages": [{"source": chunks[i][1], "text": chunks[i][0][:600]} for i in best if scores[i] > 0]}

    def list_issues(self, scope: str) -> dict:
        keep = [i for i in self.review["issues"] if scope != "open" or i["level"] == "blocker" or (i["needs_ack"] and not i["ack"])]
        return {"can_finalize": self.review["can_finalize"], "issues": [
            {"id": i["id"], "level": i["level"], "needs_confirmation": i["needs_ack"], "confirmed_by": (i["ack"] or {}).get("by"),
             "section": i["section"], "message": i["message"]} for i in keep]}

    def show(self, kind: str, id: str) -> dict:
        self.ui.append({"kind": kind, "id": id})
        return {"ok": True}

    def propose_edit(self, block: str, text: str, reason: str) -> dict:
        target = next((b for b in self.draft.blocks() if b.id == block), None)
        if target is None or not target.slot:
            return {"ok": False, "error": "Only narrative paragraphs can be changed. Text built from the flash is corrected "
                    "in the source file, followed by a new run."}
        self.proposals.append({"block": block, "text": text, "reason": reason, "current": MARKER.sub(r"\2", target.text)})
        return {"ok": True, "note": "Shown to the reviewer, who decides whether to apply it."}

    def call(self, name: str, args: dict) -> dict:
        if name not in {t["name"] for t in TOOLS}:
            return {"error": f"no tool named {name}"}
        try:
            return getattr(self, name)(**args)
        except Exception as exc:  # the model sees the failure and can try another way
            return {"error": f"{type(exc).__name__}: {exc}"}


def answer(out: Path, inputs: Path, question: str, history: list[dict]) -> dict:
    """One reviewer question -> {answer, ui commands, proposed edits}. `history` is earlier turns as plain text."""
    llm = LLM(Path(".pmr_cache"), report.load_template()["models"])
    if not llm.has("anthropic"):
        return {"answer": "The assistant needs ANTHROPIC_API_KEY. Everything else on this page works without it.", "ui": [], "proposals": []}
    desk, client = Desk(out, inputs), anthropic.Anthropic()
    messages = [{"role": h["role"], "content": h["content"]} for h in history] + [{"role": "user", "content": question}]
    try:
        for _ in range(MAX_TURNS):
            reply = client.messages.create(model=llm.models["anthropic"], max_tokens=16000, system=SYSTEM, tools=TOOLS,
                                           messages=messages, output_config={"effort": "medium"})
            if reply.stop_reason != "tool_use":
                break
            messages.append({"role": "assistant", "content": reply.content})  # thinking blocks go back unchanged
            messages.append({"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": b.id, "content": json.dumps(desk.call(b.name, b.input))}
                for b in reply.content if b.type == "tool_use"]})
    except anthropic.APIError as exc:
        return {"answer": f"The assistant could not be reached ({type(exc).__name__}).", "ui": desk.ui, "proposals": desk.proposals}
    text = "".join(b.text for b in reply.content if b.type == "text").strip()
    return {"answer": text or "The assistant did not return an answer.", "ui": desk.ui, "proposals": desk.proposals}
