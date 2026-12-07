"""The run, as a LangGraph graph with a checkpointed pause for human review.

    discover -> load -> compute -> narrate -> render -> review (pause) -> finalize
         \\________\\_________\\________ any failure ______> fail (a report of what is missing, never a crash)

The graph pauses inside `review`. Its state is checkpointed in the run folder (SQLite), so the reviewer
can come back in another process, hours later: every acknowledgement, edit and approval resumes the same
run. After each reviewer action the draft is rendered and verified again before the next pause.

Graph state holds only plain data (the draft, the issues, the reviewer's actions). The parsed workbooks
and documents live in `_RUNS` for the first leg of the run and are not needed after the pause.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import platform
import sqlite3
import time
import traceback
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path
from typing import TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from . import compute, consistency, documents, entities, flash, ic_log, narrative, prior_report, render, report, verify
from .contracts import Claim, Issue, Quarter, Source
from .discover import discover
from .llm import LLM
from .report import MARKER, Draft

PACKAGES = ("openpyxl", "pymupdf", "python-pptx", "reportlab", "langgraph", "anthropic", "openai")


class State(TypedDict, total=False):
    client: str
    quarter: str
    inputs: str
    out: str
    failed: bool
    issues: list[dict]  # from reading, computing and writing; fixed once the draft exists
    verify_issues: list[dict]  # recomputed after every render
    draft: dict
    record: dict  # run facts for manifest.json and run.json
    acks: dict[str, dict]
    history: list[dict]
    status: str  # draft | final | failed
    pdf: str


@dataclass
class Run:
    """Working objects of the first leg of a run. Not checkpointed."""
    started: float = field(default_factory=time.monotonic)
    template: dict = field(default_factory=report.load_template)
    inp: object = None
    flash: object = None
    prior: object = None
    activity: object = None
    resolver: object = None
    docs: list = field(default_factory=list)
    slides: list = field(default_factory=list)
    facts: object = None
    llm: LLM | None = None


_RUNS: dict[str, Run] = {}


def _dump(path: Path, data) -> None:
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False, default=str) + "\n", encoding="utf-8")


def issue_id(issue: dict) -> str:
    """Stable across re-verification, so an acknowledgement stays attached to the same finding."""
    return "i" + hashlib.sha256(f"{issue['code']}|{issue['message']}".encode()).hexdigest()[:8]


def _issues(items: list[Issue]) -> list[dict]:
    return [asdict(i) for i in items]


# ---------- first leg: read, compute, write ----------

def _discover(state: State) -> State:
    run = _RUNS[state["out"]]
    run.inp = discover(Path(state["inputs"]), state["client"], Quarter.parse(state["quarter"]))
    inp = run.inp
    _dump(Path(state["out"]) / "inventory.json", {
        "client_requested": state["client"], "client_resolved": inp.client_name, "client_code": inp.client_code,
        "client_evidence": inp.client_evidence, "quarter": inp.quarter.code,
        "files": [{"file": f.rel, "kind": f.kind, "client": f.client, "quarter": f.quarter.code if f.quarter else None,
                   "decision": f.decision} for f in inp.inventory]})
    return {"issues": _issues(inp.issues), "failed": inp.flash is None}


def _load(state: State) -> State:
    run = _RUNS[state["out"]]
    inp, issues = run.inp, []
    run.flash = flash.load(inp.path(inp.flash), inp.flash)
    if inp.prior:
        run.prior = prior_report.load(inp.path(inp.prior), inp.prior)
        issues += run.prior.issues
    run.resolver = entities.Resolver([f.name for f in run.flash.funds()])
    if inp.ic_logs:
        decisions, ic_issues = ic_log.load([(inp.path(r), r) for r in inp.ic_logs])
        run.activity = ic_log.activity(decisions, [inp.client_code, inp.client_name], inp.quarter, run.resolver,
                                       run.prior.text if run.prior else "")
        issues += ic_issues + run.activity.issues
    # Documents may be about a held fund or about a commitment that is only in the IC log.
    pending = [x.fund for x in (run.activity.new + run.activity.open if run.activity else [])]
    names = entities.Resolver(list(dict.fromkeys(run.resolver.entities + pending)), trace=run.resolver.trace)
    for rel in inp.manager_reports:
        doc = documents.read_pdf(inp.path(rel), rel)
        if not doc.text.strip():
            issues.append(Issue("warning", "no_text_layer", f"{rel} has no readable text (a scanned document) and was not used.",
                                sources=[Source(rel)]))
            continue
        match = documents.match_fund(doc, names)
        doc.fund = match.entity
        if match.status == "ambiguous":
            issues.append(Issue("warning", "entity_ambiguous", f"{rel} could not be tied to one fund ({match.reason}); it was "
                                "not used. Confirm which fund it belongs to.", needs_ack=True, sources=[Source(rel)]))
        run.docs.append(doc)
    if inp.deck:
        run.slides = documents.read_deck(inp.path(inp.deck))
    return {"issues": state["issues"] + _issues(issues)}


def _compute(state: State) -> State:
    run = _RUNS[state["out"]]
    inp, rules = run.inp, run.template["rules"]
    series = [compute.load_allocation(inp.path(r), r, inp.quarter) for r in inp.allocation]
    run.facts = compute.compute(run.flash, run.prior, run.activity, series, inp.quarter, rules["featured_per_category"],
                                rules["twr_horizons"])
    draft = report.build(run.facts, inp, run.flash, run.prior, run.template)
    flash_pdf = documents.read_pdf(inp.path(inp.flash_pdf), inp.flash_pdf) if inp.flash_pdf else None
    cross, cross_issues = consistency.check(run.facts, flash_pdf, run.docs, run.prior, [s.title for s in draft.sections])
    record = {"entity_resolution": [asdict(m) for m in run.resolver.trace],
              "footing_checks": [asdict(c) for c in run.facts.checks], "cross_document_checks": [asdict(c) for c in cross]}
    return {"draft": draft.to_json(), "record": record, "issues": state["issues"] + _issues(run.facts.issues + cross_issues)}


def _narrate(state: State) -> State:
    run, draft = _RUNS[state["out"]], Draft.from_json(state["draft"])
    run.llm = LLM(Path(".pmr_cache"), run.template["models"])
    issues, paragraphs = narrative.narrate(draft, run.facts, run.docs, run.slides, run.inp.deck, run.prior, run.llm, run.template)
    files = sorted(f.rel for f in run.inp.inventory)
    record = state["record"] | {
        "narrative": paragraphs, "models": run.llm.summary(), "seconds": round(time.monotonic() - run.started, 1),
        "inputs_sha256": {rel: hashlib.sha256(run.inp.path(rel).read_bytes()).hexdigest() for rel in files},
        "environment": {"python": platform.python_version(), "platform": platform.system(),
                        "packages": {p: metadata.version(p) for p in PACKAGES}}}
    return {"draft": draft.to_json(), "record": record, "issues": state["issues"] + _issues(issues)}


# ---------- second leg: render, review, finalize (uses graph state only) ----------

def _name(draft: Draft, final: bool) -> str:
    return f"{draft.client_code}_{draft.quarter_code}_PMR{'' if final else '_DRAFT'}.pdf"


def review_state(state: State) -> dict:
    """What a reviewer needs: every issue, whether it is acknowledged, and whether the report can be finalized."""
    acks, seen, issues = state.get("acks", {}), set(), []
    for i in state.get("issues", []) + state.get("verify_issues", []):
        iid = issue_id(i)
        if iid not in seen:
            seen.add(iid)
            issues.append({"id": iid, **i, "ack": acks.get(iid)})
    blockers = [i for i in issues if i["level"] == "blocker"]
    waiting = [i for i in issues if i["needs_ack"] and not i["ack"]]
    return {"status": state.get("status", "draft"), "client": state["client"], "quarter": state["quarter"],
            "pdf": state.get("pdf"), "can_finalize": not blockers and not waiting and state.get("status") == "draft",
            "blockers": len(blockers), "warnings": len(issues) - len(blockers), "awaiting_confirmation": len(waiting),
            "issues": issues, "history": state.get("history", [])}


def _write(state: State, draft: Draft, final: bool) -> State:
    out, template = Path(state["out"]), report.load_template()
    pdf = out / _name(draft, final)
    render.render(draft, template, pdf, final)
    found = _issues(verify.check(draft, pdf, Path(state["inputs"])))
    new = {**state, "draft": draft.to_json(), "verify_issues": found, "pdf": pdf.name}
    _dump(out / "draft.json", new["draft"])
    _dump(out / "manifest.json", {
        "client": draft.client_name, "quarter": draft.quarter_code,
        "claims": [{**asdict(c), "sources": [{**asdict(s), "locator": s.locator()} for s in c.sources]} for c in draft.claims],
        **{k: state["record"][k] for k in ("entity_resolution", "footing_checks", "cross_document_checks")}})
    _dump(out / "run.json", {"client": state["client"], "quarter": state["quarter"], **{
        k: v for k, v in state["record"].items() if k not in ("entity_resolution", "footing_checks", "cross_document_checks")}})
    return {"draft": new["draft"], "verify_issues": found, "pdf": pdf.name}


def _render(state: State) -> State:
    return {**_write({**state, "status": "draft"}, Draft.from_json(state["draft"]), final=False), "status": "draft"}


def _event(action: dict, result: str) -> dict:
    return {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **action, "result": result}


def _review(state: State) -> Command:
    action = interrupt(review_state(state))  # the run stops here until a reviewer acts
    kind, by = action.get("action"), (action.get("by") or "").strip()
    history, now = state.get("history", []), review_state(state)
    if not by:
        return Command(goto="review", update={"history": history + [_event(action, "refused: the reviewer's name is required")]})
    if kind == "ack":
        if action.get("issue") not in {i["id"] for i in now["issues"]}:
            return Command(goto="review", update={"history": history + [_event(action, "refused: no such issue")]})
        acks = state.get("acks", {}) | {action["issue"]: {"by": by, "at": _event({}, "")["at"]}}
        return Command(goto="render", update={"acks": acks, "history": history + [_event(action, "acknowledged")]})
    if kind in ("edit", "reject"):
        draft = Draft.from_json(state["draft"])
        block = next((b for b in draft.blocks() if b.id == action.get("block")), None)
        if block is None or not block.slot:
            # Paragraphs built from the flash are not editable here: correct the source file and run again.
            return Command(goto="review", update={"history": history + [_event(action, "refused: only narrative paragraphs can be changed")]})
        gone = {cid for cid, _ in MARKER.findall(block.text)}
        draft.claims = [c for c in draft.claims if c.id not in gone]
        if kind == "reject":
            block.text, block.status, block.origin = report.load_template()["text"]["narrative_rejected"], "rejected", "template"
        else:
            cid = f"c{max(int(c.id[1:]) for c in draft.claims) + 1}"
            text = " ".join(str(action.get("text", "")).split())
            draft.claims.append(Claim(cid, next(s.title for s in draft.sections if block in s.blocks), "reviewer",
                                      f"written by reviewer {by}", None, [Source("review.json", note=f"entered by {by}")], display=text))
            block.text, block.status, block.origin = f"{{{{{cid}|{text}}}}}", "ok", "reviewer"
        return Command(goto="render", update={"draft": draft.to_json(), "history": history + [_event(action, "applied")]})
    if kind == "finalize":
        if not now["can_finalize"]:
            why = f"{now['blockers']} blocker(s), {now['awaiting_confirmation']} item(s) awaiting confirmation"
            return Command(goto="review", update={"history": history + [_event(action, f"refused: {why}")]})
        return Command(goto="finalize", update={"history": history + [_event(action, "approved")]})
    return Command(goto="review", update={"history": history + [_event(action, "refused: unknown action")]})


def _finalize(state: State) -> State:
    done = {**state, "status": "final"}
    return {**_write(done, Draft.from_json(state["draft"]), final=True), "status": "final"}


def _fail(state: State) -> State:
    return {"status": "failed"}


def _guard(fn, doing: str):
    """A node that raises becomes a blocker the reviewer can read, and the run ends in `fail`."""
    def node(state: State) -> State:
        try:
            return fn(state)
        except Exception as exc:  # any unreadable input must end in a report, not a traceback
            where = traceback.extract_tb(exc.__traceback__)[-1]
            issue = Issue("blocker", "unexpected_input", f"The run stopped while {doing}: "
                          f"{type(exc).__name__}: {exc} ({Path(where.filename).name}:{where.lineno}).")
            return {"issues": state.get("issues", []) + _issues([issue]), "failed": True}
    return node


CONFIG = {"configurable": {"thread_id": "run"}}


@contextlib.contextmanager
def _graph(out: Path):
    g = StateGraph(State)
    first = [("discover", _discover, "finding the input files"), ("load", _load, "reading the input files"),
             ("compute", _compute, "computing the figures"), ("narrate", _narrate, "writing the narrative")]
    for (name, fn, doing), nxt in zip(first, [f[0] for f in first[1:]] + ["render"]):
        g.add_node(name, _guard(fn, doing))
        g.add_conditional_edges(name, lambda s, nxt=nxt: "fail" if s.get("failed") else nxt, {"fail": "fail", nxt: nxt})
    g.add_node("render", _render)
    g.add_node("review", _review, destinations=("render", "review", "finalize"))
    g.add_node("finalize", _finalize)
    g.add_node("fail", _fail)
    g.add_edge(START, "discover")
    g.add_edge("render", "review")
    g.add_edge("finalize", END)
    g.add_edge("fail", END)
    conn = sqlite3.connect(out / "checkpoint.sqlite", check_same_thread=False)
    try:
        yield g.compile(checkpointer=SqliteSaver(conn))
    finally:
        conn.close()  # Windows will not let a later run replace a file that is still open


# ---------- entry points ----------

def run_dir(out_root: Path, client: str, quarter: str) -> Path:
    return out_root / ("".join(ch if ch.isalnum() else "_" for ch in client).strip("_") + "_" + quarter.upper())


def start(client: str, quarter: str, inputs: Path, out_root: Path) -> dict:
    """Generate a draft and stop at review. Returns the review state (also written to review.json)."""
    quarter = Quarter.parse(quarter).code
    out = run_dir(out_root, client, quarter)
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*"):  # a new run replaces the previous one for the same client and quarter
        if old.is_file():
            old.unlink()
    _RUNS[str(out)] = Run()
    try:
        with _graph(out) as graph:
            graph.invoke({"client": client, "quarter": quarter, "inputs": str(inputs), "out": str(out)}, CONFIG)
    finally:
        del _RUNS[str(out)]
    return status(out)


def act(out: Path, action: dict) -> dict:
    """Apply one reviewer action (ack | edit | reject | finalize) to a paused run."""
    if status(out)["status"] == "draft":
        with _graph(out) as graph:
            graph.invoke(Command(resume=action), CONFIG)
    return status(out)


def state_of(out: Path) -> State:
    with _graph(out) as graph:
        return graph.get_state(CONFIG).values


def status(out: Path) -> dict:
    """The review state, from the checkpoint (the single record of the run); mirrored to review.json for readers."""
    review = review_state(state_of(out))
    _dump(out / "review.json", review)
    return review
