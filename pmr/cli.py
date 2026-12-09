"""Command line. The only required inputs are the client and the quarter (SPEC §1.20).

    python -m pmr CPERS 4Q25                      generate the draft and stop for review
    python -m pmr CPERS 4Q25 --preflight          list the files found and what each would be used for
    python -m pmr CPERS 4Q25 --status             show the review state of the last run
    python -m pmr CPERS 4Q25 --ack all --by "A. Reviewer"
    python -m pmr CPERS 4Q25 --finalize --by "A. Reviewer"
    python -m pmr                                 open the review page in a browser
    python -m pmr --check                         confirm each API key can reach its configured model
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from . import pipeline
from .contracts import Quarter
from .discover import discover


def load_env(path: Path = Path(".env")) -> None:
    """Local convenience: KEY=value lines from .env, never overriding the real environment."""
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            key, sep, value = line.strip().partition("=")
            if sep and not key.startswith("#"):
                os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def show(review: dict, out: Path) -> None:
    print(f"\n{review['client']} {review['quarter']} — {review['status'].upper()}"
          + (f" — {out / review['pdf']}" if review.get("pdf") else ""))
    print(f"{review['blockers']} blocker(s), {review['warnings']} warning(s), "
          f"{review['awaiting_confirmation']} awaiting confirmation")
    for i in review["issues"]:
        mark = "BLOCKER" if i["level"] == "blocker" else "confirm" if i["needs_ack"] and not i["ack"] else "warning"
        done = f"  [confirmed by {i['ack']['by']}]" if i["ack"] else ""
        print(f"  {i['id']}  {mark:8} {i['message']}{done}")
    if review["status"] == "draft":
        print("\nReady to finalize." if review["can_finalize"] else "\nCannot be finalized yet: clear the blockers and "
              "confirm the items marked 'confirm'.")
    print(f"Run folder: {out}")


def check() -> int:
    """One small live call per configured model, so a key or model problem shows before a run, not inside one."""
    import time
    from .llm import KEYS, LLM
    from .report import load_template
    llm = LLM(Path(".pmr_cache"), load_template()["models"])
    print(f"Python {sys.version.split()[0]} on {sys.platform}")
    question = f"Reply that you are reachable. ({time.time()})"  # unique, so the answer cannot come from the cache
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"], "additionalProperties": False}
    bad = 0
    for provider, key in KEYS.items():
        if not llm.has(provider):
            print(f"  {provider:10} {llm.models[provider]:28} {key} is not set: this provider will not be used")
            continue
        answers = [llm.ask("check", "Answer in JSON.", [question], schema, provider, effort="low")]
        if provider == "openai":
            answers.append(llm.embed([question]))
        errors = [c["error"] for c in llm.calls if c["provider"] == provider and "error" in c]
        bad += bool(errors)
        print(f"  {provider:10} {llm.models[provider]:28} " + ("FAILED: " + errors[0] if errors else "reachable"))
    print("With no key set, the report is produced without narrative or chart readings." if not llm.primary() else "")
    return 1 if bad else 0


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # Windows consoles default to a legacy code page
    load_env()
    p = argparse.ArgumentParser(prog="python -m pmr", description="Generate a quarterly Performance Measurement Report.")
    p.add_argument("client", nargs="?", help="client short code or name, e.g. CPERS")
    p.add_argument("quarter", nargs="?", help="reporting quarter, e.g. 4Q25")
    p.add_argument("--inputs", type=Path, default=Path("inputs"), help="folder holding the input files (default: inputs)")
    p.add_argument("--out", type=Path, default=Path("runs"), help="folder for run output (default: runs)")
    p.add_argument("--chart-replay", type=Path, help="reuse a run's chart-evidence.json for the identical market deck")
    p.add_argument("--check", action="store_true", help="confirm each API key can reach its configured model, then exit")
    p.add_argument("--preflight", action="store_true", help="only list the files found and how each would be used")
    p.add_argument("--status", action="store_true", help="show the review state of the existing run")
    p.add_argument("--ack", metavar="ISSUE", help="confirm one issue by id, or 'all' for every item awaiting confirmation")
    p.add_argument("--finalize", action="store_true", help="approve the draft and produce the final PDF")
    p.add_argument("--by", default="", help="reviewer's name, required for --ack and --finalize")
    p.add_argument("--port", type=int, default=8765, help="port for the review page")
    a = p.parse_args(argv)
    if a.chart_replay and (not a.client or a.status or a.ack or a.finalize or a.preflight):
        p.error("--chart-replay requires a new command-line generation")

    if a.check:
        return check()
    if not a.client:
        from .review_app import serve
        return serve(a.inputs, a.out, a.port)
    try:
        quarter = Quarter.parse(a.quarter or "")
    except ValueError:
        p.error("give the quarter as, for example, 4Q25")
    out = pipeline.run_dir(a.out, a.client, quarter.code)

    if a.preflight:
        inp = discover(a.inputs, a.client, quarter)
        print(f"Client: {inp.client_name or 'not resolved'} ({inp.client_code or '-'}); quarter {quarter.label}")
        for f in inp.inventory:
            print(f"  {f.rel:55} {f.kind:15} {f.decision}")
        for i in inp.issues:
            print(f"  {i.level.upper()}: {i.message}")
        return 2 if any(i.level == "blocker" for i in inp.issues) else 0

    if a.status or a.ack or a.finalize:
        if not (out / "checkpoint.sqlite").exists():
            print(f"No run found in {out}. Generate the draft first.")
            return 2
        review = pipeline.status(out)
        ids = [i["id"] for i in review["issues"] if i["needs_ack"] and not i["ack"]] if a.ack == "all" else [a.ack] if a.ack else []
        for iid in ids:
            review = pipeline.review_action(out, {"action": "ack", "issue": iid, "by": a.by})
        if a.finalize:
            review = pipeline.review_action(out, {"action": "finalize", "by": a.by})
        show(review, out)
        if review["history"] and review["history"][-1]["result"].startswith("refused"):
            print("Last action " + review["history"][-1]["result"])
            return 2
        return 0

    try:
        review = pipeline.start(a.client, quarter.code, a.inputs, a.out, chart_replay=a.chart_replay)
    except ValueError as exc:
        p.error(str(exc))
    show(review, out)
    return 2 if review["status"] == "failed" else 0
