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
import re
import sqlite3
import time
import traceback
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from importlib import metadata
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from . import compute, consistency, documents, entities, flash, ic_log, narrative, render, report, verify
from .contracts import Claim, Issue, Quarter, Source
from .discover import discover
from .llm import LLM
from .report import MARKER, Draft

MANIFEST_KEYS = ("entity_resolution", "footing_checks", "cross_document_checks")  # the rest of the record goes to run.json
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
    pending_approval: dict
    step: int  # how many review changes are in effect; undo lowers it, redo raises it
    steps: int  # how many can be in effect: the redo limit
    chart_replay: str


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
    deck_hash: str | None = None
    facts: object = None


# Keyed by run folder. Set when a run starts and removed when its first leg ends; stages fetch it by state["out"].
# A run resumed for review has none: render, review and finalize work from the checkpointed state alone.
_RUNS: dict[str, Run] = {}


def _dump(path: Path, data) -> None:
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False, default=str) + "\n", encoding="utf-8")


def issue_id(issue: dict) -> str:
    """Stable across re-verification, so an acknowledgement stays attached to the same finding."""
    return "i" + hashlib.sha256(f"{issue['code']}|{issue['message']}".encode()).hexdigest()[:8]


def _issues(items: list[Issue]) -> list[dict]:
    return [asdict(i) for i in items]


# ---------- first leg: read, compute, write ----------

def _write_inventory(out: Path, client: str, inp) -> None:
    _dump(out / "inventory.json", {
        "client_requested": client, "client_resolved": inp.client_name, "client_code": inp.client_code,
        "client_evidence": inp.client_evidence, "quarter": inp.quarter.code,
        "files": [{"file": f.rel, "kind": f.kind, "client": f.client, "quarter": f.quarter.code if f.quarter else None,
                   "decision": f.decision} for f in inp.inventory]})


def _discover(state: State) -> State:
    """Stage 1: classify every file in the inputs folder and pick the ones for this client and quarter."""
    run = _RUNS[state["out"]]
    inp = run.inp = discover(Path(state["inputs"]), state["client"], Quarter.parse(state["quarter"]))
    _write_inventory(Path(state["out"]), state["client"], inp)
    return {"issues": _issues(inp.issues), "failed": inp.flash is None}


def _load(state: State) -> State:
    """Stage 2: read the flash, the prior report and the committee log, match manager reports to funds, read the deck."""
    run = _RUNS[state["out"]]
    inp, issues = run.inp, []
    run.flash = flash.load(inp.path(inp.flash), inp.flash)
    if not run.flash.has_data:  # the loader has already said which sheet or table is missing
        return {"issues": state["issues"] + _issues(run.flash.issues), "failed": True}
    if inp.prior:
        run.prior = next(f.parsed for f in inp.inventory if f.rel == inp.prior)
        issues += run.prior.issues
    run.resolver = entities.Resolver([f.name for f in run.flash.funds()])
    if inp.ic_logs:
        decisions, ic_issues = ic_log.load([(inp.path(r), r) for r in inp.ic_logs])
        run.activity = ic_log.activity(decisions, [inp.client_code, inp.client_name], inp.quarter, run.resolver,
                                       run.prior.text if run.prior else "")
        issues += ic_issues + run.activity.issues
    # Documents may be about a held fund or about a commitment that is only in the IC log.
    pending = [x.fund for x in (run.activity.new + run.activity.open if run.activity else [])]
    pending = [n for n in dict.fromkeys(pending) if not run.resolver.resolve(n, "IC log", record=False).entity]
    names = entities.Resolver(run.resolver.entities + pending, trace=run.resolver.trace)
    inventory = {f.rel: f for f in inp.inventory}
    reports_by_fund = {}
    for rel in inp.manager_reports:
        doc = documents.read_pdf(inp.path(rel), rel)
        match = documents.match_fund(doc, names)
        doc.fund = match.entity
        if match.status == "ambiguous":
            issues.append(Issue("warning", "entity_ambiguous", f"{rel} could not be tied to one fund ({match.reason}); it was "
                                "not used. Confirm which fund it belongs to.", needs_ack=True, sources=[Source(rel)]))
        if doc.fund:
            reports_by_fund.setdefault(doc.fund, []).append(doc)
        else:
            inventory[rel].decision = "ignored: no unique match to a holding or commitment"
            if match.status != "ambiguous":  # a report left unused must reach the reviewer, not only the inventory
                issues.append(Issue("warning", "report_unmatched", f"{rel} was not tied to any holding or commitment and was "
                                    "not used.", sources=[Source(rel)]))
    for fund, docs in reports_by_fund.items():
        if len(docs) == 1 or len({hashlib.sha256(inp.path(d.rel).read_bytes()).digest() for d in docs}) == 1:
            run.docs.append(docs[0])
            for doc in docs[1:]:
                inventory[doc.rel].decision = f"ignored: identical to {docs[0].rel}"
        else:
            for doc in docs:
                inventory[doc.rel].decision = f"ignored: conflicting manager reports for {fund}"
            issues.append(Issue("warning", "manager_reports_conflict", f"Multiple different reports match {fund}; "
                                "commentary from those reports is withheld. Keep the intended report and generate again.",
                                "Performance Update", needs_ack=True, sources=[Source(d.rel) for d in docs]))
    _write_inventory(Path(state["out"]), state["client"], inp)
    if inp.deck:
        deck_bytes = inp.path(inp.deck).read_bytes()
        run.deck_hash = hashlib.sha256(deck_bytes).hexdigest()
        run.slides = documents.read_deck(BytesIO(deck_bytes))
    return {"issues": state["issues"] + _issues(issues)}


def _compute(state: State) -> State:
    """Stage 3: compute every figure, build the draft of sections and blocks, and run the cross-document checks."""
    run = _RUNS[state["out"]]
    inp, rules = run.inp, run.template["rules"]
    series = [compute.load_allocation(inp.path(r), r, inp.quarter) for r in inp.allocation]
    run.facts = compute.compute(run.flash, run.prior, run.activity, series, inp.quarter, rules["featured_per_category"],
                                rules["twr_horizons"])
    selected = run.facts.allocation[-1][2].sources[0].file if run.facts.allocation else None
    conflicts = {s.file for i in run.facts.issues if i.code == "allocation_ambiguous" for s in i.sources}
    for info in inp.inventory:
        if info.rel not in inp.allocation:
            continue
        if info.rel == selected:
            info.decision = "used as allocation: the only history; its closing figures differ from the flash (flagged)" \
                if any(i.code == "allocation_mismatch" for i in run.facts.issues) else \
                "used as allocation: closing NAV and target match the flash"
        elif info.rel in conflicts:
            info.decision = "ignored: conflicting history with matching closing figures"
        else:
            info.decision = "ignored: not the selected allocation history"
    _write_inventory(Path(state["out"]), state["client"], inp)
    draft = report.build(run.facts, inp, run.flash, run.prior, run.template)
    flash_pdf = documents.read_pdf(inp.path(inp.flash_pdf), inp.flash_pdf) if inp.flash_pdf else None
    cross, cross_issues = consistency.check(run.facts, flash_pdf, run.docs, run.prior, [s.title for s in draft.sections])
    record = {"entity_resolution": [asdict(m) for m in run.resolver.trace],
              "footing_checks": [asdict(c) for c in run.facts.checks], "cross_document_checks": [asdict(c) for c in cross]}
    unread = [Issue("blocker", "figure_missing", f"{what} could not be read from the inputs and is printed as n/a.", section)
              for section, what in draft.missing]
    return {"draft": draft.to_json(), "record": record, "issues": state["issues"] + _issues(run.facts.issues + cross_issues + unread)}


def _narrate(state: State) -> State:
    """Stage 4: read the deck's charts, then fill the model-written paragraphs (or say why they are absent)."""
    run, draft = _RUNS[state["out"]], Draft.from_json(state["draft"])
    llm = LLM(Path(".pmr_cache"), run.template["models"])
    points, chart_issues, evidence_record = [], [], None
    deck = run.inp.deck
    if replay := state.get("chart_replay"):
        try:
            if not deck:
                raise ValueError("no unique market outlook was selected")
            raw = Path(replay).read_bytes()
            snapshot = json.loads(raw)
            points = narrative.replay_charts(snapshot, deck, run.deck_hash, run.slides)
            evidence_record = {"mode": "replay", "sha256": hashlib.sha256(raw).hexdigest()}
        except (OSError, ValueError, OverflowError) as exc:
            chart_issues.append(Issue("blocker", "chart_replay_invalid", f"Cannot replay chart evidence: {exc}. "
                                      "Supply matching evidence or regenerate without replay.", "Market Update"))
    elif deck and llm.primary():
        points, chart_issues = narrative.read_charts(run.slides, deck, llm, run.template["rules"]["chart_cross_check_tolerance"])
        if points:
            snapshot = {"version": 1, "deck_sha256": run.deck_hash, "models": llm.models,
                        "readings": [{"slide": e.source.slide, "point": asdict(e.point)} for e in points]}
            evidence_record = {"mode": "extracted"}
    if evidence_record:
        _dump(Path(state["out"]) / "chart-evidence.json", snapshot)
    if deck:  # after the export above: replay evidence holds model readings only
        points = narrative.chart_data(run.slides, deck) + points
    issues, paragraphs = narrative.narrate(draft, run.facts, run.docs, run.slides, deck, run.prior, llm, run.template, points)
    if failed := [c for c in llm.calls if "error" in c]:  # a key that cannot reach its model must not look like thin evidence
        first = failed[0]
        issues.append(Issue("warning", "model_calls_failed", f"{len(failed)} of {len(llm.calls)} model calls failed, so "
                            f"narrative or chart readings may be missing. First failure ({first['provider']}, "
                            f"{first['model']}, {first['purpose']}): {first['error']}"))
    files = sorted(f.rel for f in run.inp.inventory)
    hashes = {rel: hashlib.sha256(run.inp.path(rel).read_bytes()).hexdigest() for rel in files}
    if deck:
        hashes[deck] = run.deck_hash
    record = state["record"] | {
        "narrative": paragraphs, "models": llm.summary(), "seconds": round(time.monotonic() - run.started, 1),
        "inputs_sha256": hashes, "chart_evidence": evidence_record,
        "selected_inputs": [f.rel for f in run.inp.inventory if f.decision.startswith("used")],
        "environment": {"python": platform.python_version(), "platform": platform.system(),
                        "packages": {p: metadata.version(p) for p in PACKAGES}}}
    return {"draft": draft.to_json(), "record": record, "issues": state["issues"] + _issues(chart_issues + issues)}


# ---------- second leg: render, review, finalize (uses graph state only) ----------

def _name(draft: Draft, final: bool) -> str:
    return f"{draft.client_code}_{draft.quarter_code}_PMR{'' if final else '_DRAFT'}.pdf"


def review_state(state: State) -> dict:
    """What a reviewer needs: every issue, whether it is acknowledged, and whether the report can be finalized."""
    acks, seen, issues = state.get("acks", {}), set(), []
    step, live = state.get("step", 0), _live(state)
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
            "issues": issues, "can_undo": step > 0, "can_redo": step < state.get("steps", 0),
            "history": [{**h, "undone": True} if "step" in h and h not in live else h for h in state.get("history", [])]}


def _write(state: State, draft: Draft, final: bool) -> State:
    out, template = Path(state["out"]), report.load_template()
    pdf = out / _name(draft, final)
    with TemporaryDirectory(dir=out) as staging:
        candidate = Path(staging) / pdf.name
        started, regions = render.render(draft, template, candidate, final)
        found = _issues(verify.check(draft, candidate, Path(state["inputs"]), started, regions))
        if final and any(i["level"] == "blocker" for i in found):
            return {"verify_issues": found}
        candidate.replace(pdf)
    _dump(out / "draft.json", draft.to_json())
    _dump(out / "manifest.json", {
        "client": draft.client_name, "quarter": draft.quarter_code,
        "claims": [{**asdict(c), "sources": [{**asdict(s), "locator": s.locator()} for s in c.sources]} for c in draft.claims],
        **({"chart_corrections": corrections} if (corrections := _chart_corrections(state)) else {}),
        **{k: state["record"][k] for k in MANIFEST_KEYS}})
    _dump(out / "run.json", {"client": state["client"], "quarter": state["quarter"], **{
        k: v for k, v in state["record"].items() if k not in MANIFEST_KEYS}})
    return {"draft": draft.to_json(), "verify_issues": found, "pdf": pdf.name}


def _render(state: State) -> State:
    """Stage 5: write the draft PDF, manifest and review files. Runs again after every review action."""
    return {**_write(state, Draft.from_json(state["draft"]), final=False), "status": "draft"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _event(action: dict, result: str) -> dict:
    return {"at": _now(), **action, "result": result}


def _live(state: State) -> list[dict]:
    """The review changes still in effect. One that was undone, or replaced by a new change after an undo, drops out;
    the history itself is never shortened."""
    latest = {h["step"]: h for h in state.get("history", []) if "step" in h}
    return [h for n, h in latest.items() if n <= state.get("step", 0)]


def _chart_corrections(state: State) -> list[dict]:
    live = _live(state)
    return [h for h in state.get("history", []) if h["action"] == "correct_chart" and h["result"] == "applied"
            and ("step" not in h or h in live)]


def chart_image(state: State, claim: Claim) -> tuple[bytes, str]:
    """Return the chart image from the exact deck that produced this claim."""
    if claim.kind != "chart" or len(claim.sources) != 1:
        raise ValueError("This claim has no chart exhibit.")
    source = claim.sources[0]
    exhibit = re.match(r"exhibit (\d+):", source.note or "")
    recorded = state["record"]["inputs_sha256"].get(source.file)
    if not exhibit or not source.slide or not recorded:
        raise ValueError("No chart image location was recorded for this claim.")
    deck = (Path(state["inputs"]) / source.file).read_bytes()
    if hashlib.sha256(deck).hexdigest() != recorded:
        raise ValueError("The source deck changed. Generate a new draft before reviewing it.")
    try:
        blob, media_type = documents.read_deck(BytesIO(deck))[source.slide - 1].images[int(exhibit[1]) - 1]
    except IndexError as exc:
        raise ValueError("The recorded exhibit is unavailable.") from exc
    if media_type not in narrative.IMAGE_TYPES:
        raise ValueError("The recorded exhibit has an unsupported image type.")
    return blob, media_type


def _drop_claims(draft: Draft, block, text: str = "") -> None:
    """Replace a paragraph's text and remove the claims that are then printed nowhere."""
    was = {cid for cid, _ in MARKER.findall(block.text)}
    block.text = text
    kept = {cid for b in draft.blocks()
            for cell in [b.text] + [x for row in (b.rows or []) for x in row] for cid, _ in MARKER.findall(cell)}
    draft.claims = [c for c in draft.claims if c.id not in was - kept]


def _correct_chart(state: State, draft: Draft, action: dict, by: str) -> dict:
    claim = next((c for c in draft.claims if c.id == action.get("claim") and c.kind == "chart"), None)
    if claim is None or not isinstance(claim.value, (int, float)):
        raise ValueError("only numeric chart readings can be corrected")
    reason = " ".join(str(action.get("reason") or "").split())
    raw = str(action.get("value", "")).strip()
    if not reason or len(reason) > 500:
        raise ValueError("give a correction reason of up to 500 characters")
    if len(raw) > 18 or not re.fullmatch(r"[+-]?\d+(?:\.\d+)?", raw):
        raise ValueError("enter a number, using the chart's existing unit")
    value = float(raw)
    if value == claim.value:
        raise ValueError("the replacement value is unchanged")
    image_format = re.fullmatch(r"(\$?)-?[\d,.]+(.*)", claim.display)
    if not image_format:
        raise ValueError("the chart's original unit could not be determined")
    chart_image(state, claim)
    prefix, suffix = image_format.groups()
    unit = "$" + suffix if prefix else suffix.strip()
    display = narrative._display(value, unit, "." in claim.display)
    before = {"value": claim.value, "display": claim.display}
    source = claim.sources[0]
    marker = report.mark(claim.id, claim.display)
    block = next((b for b in draft.blocks() if b.slot and b.slot.get("type") == "market" and marker in b.text), None)
    if block is None:
        raise ValueError("the chart reading is not printed in the Market Update")
    # Prose written around the old value no longer stands, so the paragraph becomes the plain statement of its readings.
    printed = [(c, "~" + report.mark(c.id, c.display) in block.text) for c in draft.claims
               if c.kind == "chart" and report.mark(c.id, c.display) in block.text]
    claim.value, claim.display = value, display
    _drop_claims(draft, block, "Market commentary was withheld after a chart correction. " + narrative.readings_sentence(
        [(c.text, estimated, report.mark(c.id, c.display)) for c, estimated in printed]))
    block.status, block.origin = "withheld", "template"

    issues, acks = [], state.get("acks", {}).copy()
    for issue in state["issues"]:
        if issue["code"] == "chart_value" and asdict(source) in issue["sources"]:
            acks.pop(issue_id(issue), None)
        else:
            issues.append(issue)
    values = "; ".join(f"{c.text}: {c.display}" for c in draft.claims if c.kind == "chart" and source in c.sources)
    issues += _issues([Issue("warning", "chart_value", f"Recheck the corrected chart on slide {source.slide} "
                             f"({source.note}). Correction: {before['display']} to {display}. {values}.",
                             claim.section, needs_ack=True, sources=[source])])
    event = _event({"action": "correct_chart", "claim": claim.id, "by": by, "reason": reason,
                    "before": before, "after": {"value": value, "display": display}, "source": asdict(source)}, "applied")
    return {"draft": draft.to_json(), "acks": acks, "issues": issues, "history": state.get("history", []) + [event]}


def _review(state: State) -> Command:
    """Stage 6: pause for a reviewer's action. Each branch routes to render (redraw), review (refused) or finalize."""
    action = interrupt(review_state(state))  # the run stops here until a reviewer acts
    kind, by = action.get("action"), (action.get("by") or "").strip()
    history, now = state.get("history", []), review_state(state)

    def refuse(why: str) -> Command:
        return Command(goto="review", update={"history": history + [_event(action, f"refused: {why}")]})

    # Undo and redo: the state before each change is kept as a file in the run folder, one per step, so the
    # checkpoint does not carry every past draft. Step n's file is the state with n changes in effect.
    at, steps = state.get("step", 0), Path(state["out"]) / "undo"

    def keep() -> None:
        steps.mkdir(exist_ok=True)
        _dump(steps / f"{at}.json", {"draft": state["draft"], "acks": state.get("acks", {}), "issues": state.get("issues", [])})

    def change(update: dict) -> Command:
        keep()
        update["history"][-1]["step"] = at + 1
        return Command(goto="render", update={**update, "step": at + 1, "steps": at + 1})

    if not by:
        return refuse("the reviewer's name is required")
    if kind in ("undo", "redo"):
        to = at - 1 if kind == "undo" else at + 1
        if not 0 <= to <= state.get("steps", 0):
            return refuse(f"there is nothing to {kind}")
        if kind == "undo" and at == state.get("steps", 0):
            keep()  # the newest state, so that redo can return to it
        return Command(goto="render", update={**json.loads((steps / f"{to}.json").read_text(encoding="utf-8")), "step": to,
                                              "history": history + [_event(action, "applied")]})
    if kind == "ack":
        if action.get("issue") not in {i["id"] for i in now["issues"]}:
            return refuse("no such issue")
        acks = state.get("acks", {}) | {action["issue"]: {"by": by, "at": _now()}}
        return change({"acks": acks, "history": history + [_event(action, "acknowledged")]})
    if kind == "correct_chart":
        try:
            result = _correct_chart(state, Draft.from_json(state["draft"]), action, by)
        except (OSError, ValueError) as exc:
            return refuse(str(exc))
        return change(result)
    if kind in ("edit", "reject"):
        draft = Draft.from_json(state["draft"])
        block = next((b for b in draft.blocks() if b.id == action.get("block")), None)
        if block is None or not block.slot:
            # Paragraphs built from the flash are not editable here: correct the source file and run again.
            return refuse("only narrative paragraphs can be changed")
        was = [c for c in draft.claims if report.mark(c.id, c.display) in block.text]
        text = " ".join(str(action.get("text", "")).split())
        if kind == "edit":
            # A reviewer may reword a paragraph, not add to it: the edit passes the same gate as model-written prose,
            # against the passages and figures the paragraph already stood on.
            support = narrative.Evidence("e1", " ".join(f"{c.text} {c.display}" for c in was), Source("review.json"), "reviewer")
            if why := narrative.gate_problem({"text": text, "evidence": ["e1"]}, {"e1": support}, block.slot.get("subject") or ""):
                return refuse(f"an edit may not add what the paragraph's sources do not state: {why}")
        _drop_claims(draft, block)
        if kind == "reject":
            block.text, block.status, block.origin = report.load_template()["text"]["narrative_rejected"], "rejected", "template"
        else:
            cid = f"c{max(int(c.id[1:]) for c in draft.claims) + 1}"
            sources = list(dict.fromkeys(s for c in was for s in c.sources)) + [Source("review.json", note=f"entered by {by}")]
            draft.claims.append(Claim(cid, next(s.title for s in draft.sections if block in s.blocks), "reviewer",
                                      f"written by reviewer {by}", None, sources, display=text))
            block.text, block.status, block.origin = report.mark(cid, text), "ok", "reviewer"
        return change({"draft": draft.to_json(), "history": history + [_event(action, "applied")]})
    if kind == "finalize":
        if not now["can_finalize"]:
            return refuse(f"{now['blockers']} blocker(s), {now['awaiting_confirmation']} item(s) awaiting confirmation")
        return Command(goto="finalize", update={"pending_approval": action})
    return refuse("unknown action")


def _finalize(state: State) -> State:
    """Stage 7: re-hash the inputs, verify the candidate PDF and publish it; any failure returns to review."""
    root = Path(state["inputs"])
    hashes = state["record"]["inputs_sha256"]
    changed = []
    for rel in state["record"].get("selected_inputs", sorted(hashes)):
        try:
            current = hashlib.sha256((root / rel).read_bytes()).hexdigest()
        except OSError:
            current = None
        if current != hashes[rel]:
            changed.append(Issue("blocker", "input_changed", f"{rel} changed or became unavailable after drafting. "
                                 "Regenerate the draft and review it again.", sources=[Source(rel)]))
    result = {"verify_issues": _issues(changed)} if changed else _write(state, Draft.from_json(state["draft"]), final=True)
    approved = "pdf" in result
    outcome = "approved" if approved else "refused: final verification failed"
    return {**result, "status": "final" if approved else "draft",
            "history": state.get("history", []) + [_event(state["pending_approval"], outcome)]}


def _fail(state: State) -> State:
    """A stage raised: record the failure so the run ends with a reason, not a traceback."""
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
    # Each of the first four stages goes to the next one, or to "fail" if it raised; render follows narrate.
    for (name, fn, doing), nxt in zip(first, [f[0] for f in first[1:]] + ["render"]):
        g.add_node(name, _guard(fn, doing))
        g.add_conditional_edges(name, lambda s, nxt=nxt: "fail" if s.get("failed") else nxt, {"fail": "fail", nxt: nxt})
    g.add_node("render", _render)
    g.add_node("review", _review, destinations=("render", "review", "finalize"))
    g.add_node("finalize", _finalize)
    g.add_node("fail", _fail)
    g.add_edge(START, "discover")
    g.add_edge("render", "review")
    # Finalize ends the run only when the final PDF was published; otherwise the reviewer gets the reason.
    g.add_conditional_edges("finalize", lambda s: END if s["status"] == "final" else "review", [END, "review"])
    g.add_edge("fail", END)
    conn = sqlite3.connect(out / "checkpoint.sqlite", check_same_thread=False)
    try:
        yield g.compile(checkpointer=SqliteSaver(conn))
    finally:
        conn.close()  # Windows will not let a later run replace a file that is still open


# ---------- entry points ----------

def run_dir(out_root: Path, client: str, quarter: str) -> Path:
    return out_root / ("".join(ch if ch.isalnum() else "_" for ch in client).strip("_") + "_" + Quarter.parse(quarter).code)


def start(client: str, quarter: str, inputs: Path, out_root: Path, *, chart_replay: Path | None = None) -> dict:
    """Generate a draft and stop at review. Returns the review state (also written to review.json)."""
    quarter = Quarter.parse(quarter).code
    out = run_dir(out_root, client, quarter)
    if chart_replay is not None and chart_replay.resolve().is_relative_to(out.resolve()):
        raise ValueError("Use a different --out folder to preserve the run providing chart evidence.")
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*"):  # a new run replaces the previous one for the same client and quarter
        if old.is_file():
            old.unlink()
    return start_in_folder(client, quarter, inputs, out, chart_replay=chart_replay)


def start_in_folder(client: str, quarter: str, inputs: Path, out: Path, *, chart_replay: Path | None = None) -> dict:
    """Generate a draft in an already reserved run folder."""
    _RUNS[str(out)] = Run()
    try:
        with _graph(out) as graph:
            initial = {"client": client, "quarter": quarter, "inputs": str(inputs), "out": str(out)}
            if chart_replay is not None:
                initial["chart_replay"] = str(chart_replay)
            graph.invoke(initial, CONFIG)
    finally:
        del _RUNS[str(out)]
    return status(out)


def review_action(out: Path, action: dict) -> dict:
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
