"""Fill the report's model-written paragraphs: fund commentary, strategy descriptions, the market update.

A model never supplies a figure of its own. It is handed numbered evidence passages and must return
sentences that each name the passages supporting them. Three gates follow, as a LangGraph loop:

    write -> code check -> judge -> (accept | revise, at most twice | drop the sentence)

The code check is deterministic: every number and every proper name in a sentence must be present in
the passages it cites. The judge is a second model call, to the other provider when its key is set,
asking only whether the passages support the sentence. What survives is printed with one manifest
claim per sentence; if nothing survives, the paragraph is withheld and says so.

Chart images have no text to check against (SPEC §1.16). Two models read each chart independently,
code keeps the points on which they agree and that sit inside the chart's axis, and a reviewer must
confirm every chart value that reaches the report before it can be finalized.
"""

from __future__ import annotations

import re
from math import isfinite
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from . import search
from .compute import Facts
from .contracts import Claim, Issue, Source, norm
from .documents import Doc, Slide
from .entities import canonical
from .llm import LLM
from .prior_report import Prior
from .report import Block, Draft, Section, mark

MAX_REVISIONS = 2
WORKERS = 6  # model calls in flight at once
PASSAGES = 14  # passages of one document shown to the writer
IMAGE_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp")
NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
# Labels of a time axis ("25Q4", "4Q21", "2025"), as against categories ("Office", "1-Yr").
PERIOD = re.compile(r"(?:[1-4]Q\d{2,4}|\d{2,4}Q[1-4]|(?:19|20)\d{2})")
FIGURE_REF = re.compile(r"\[\[(e\d+)\]\]")  # where market prose places a chart reading; code prints the value
MARKET_FIGURE = re.compile(r"\d|[%$€£]|\b(?:per cent|percent|percentage points?|basis points?|bps|dollars?|million|billion)\b", re.I)
# Capitalised words a sentence may use without finding them in the evidence.
COMMON = {"the", "fund", "quarter", "portfolio", "manager", "us", "it", "its", "a", "an", "in", "at", "on", "no", "this",
          "these", "that", "those", "there", "by", "for", "with", "as", "to", "of", "and", "over", "during", "while"}


@dataclass
class ChartPoint:
    title: str
    series: str
    label: str
    value: float
    unit: str
    estimated: bool
    exhibit: int
    readers: int  # models that read the image; 0 when code read a native chart's own data

    def evidence(self, deck: str, slide: int) -> Evidence:
        method = "two models within tolerance" if self.readers == 2 else "one model"
        note = f"exhibit {self.exhibit}: {self.title}; read from the image by {method}" if self.readers else \
            f"chart {self.exhibit}: {self.title}; read by code from the chart's embedded data"
        src = Source(deck, slide=slide, note=note)
        value = _shown(self.value, self.unit)
        estimate = " (estimated from the axis)" if self.estimated else ""
        return Evidence("", f"Slide {slide} exhibit “{self.title}” — {self.series}, {self.label}: {value}{estimate}",
                        src, "chart", self)


@dataclass
class Evidence:
    id: str
    text: str
    source: Source
    kind: str  # manager_report | deck | chart | prior_report
    point: ChartPoint | None = None
    cid: str = ""  # for a chart reading the Market Update states: its claim, and the figure exactly as printed
    shown: str = ""
    headline: bool = False  # code chose this reading for the market prose


def _schema(**props) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


_STR, _BOOL = {"type": "string"}, {"type": "boolean"}
_NULLABLE_NUMBER = {"anyOf": [{"type": "number"}, {"type": "null"}]}
SENTENCES = _schema(sentences={"type": "array", "items": _schema(
    text=_STR, evidence={"type": "array", "items": _STR}, starts_paragraph=_BOOL)})
VERDICTS = _schema(verdicts={"type": "array", "items": _schema(index={"type": "integer"}, supported=_BOOL, reason=_STR)})
CHART = _schema(is_chart=_BOOL, title=_STR, unit=_STR, axis_min=_NULLABLE_NUMBER, axis_max=_NULLABLE_NUMBER,
             series={"type": "array", "items": _schema(name=_STR, points={"type": "array", "items": _schema(
                 label=_STR, value={"type": "number"}, printed=_BOOL)})})

WRITER = """You write short passages for a quarterly Performance Measurement Report that an investment adviser sends to a \
client. You are given numbered evidence passages taken from the source documents.

Write only what the evidence states. For every sentence, list the ids of the passages that support it. Copy every \
figure and every proper name exactly as it is printed in those passages. Do not calculate, round, convert or combine \
figures, and do not add causes, outlook or opinion that the evidence does not state. A value marked "estimated from \
the axis" must be introduced with "approximately". If the evidence does not support a point, leave the point out; a \
shorter passage is always acceptable, and an empty list of sentences is the right answer when nothing can be supported.

Style: plain, measured prose in full sentences, third person. Use the past tense for what happened in the period \
and the present tense for standing facts such as a fund's strategy. Work chart figures into natural sentences. Refer to the reporting \
period as "the Quarter". No lists, no headings, no first person."""

JUDGE = """You check sentences drafted for a client report against the evidence passages each one cites. For each \
sentence decide whether the cited passages, read on their own, fully support it: every fact, figure, name, direction \
of change and causal link. A sentence is unsupported if it adds anything the passages do not say, attributes a cause \
the passages do not give, or reverses a direction. Capitalization rates and property values move inversely: a rising \
cap rate means falling values. Each passage is labelled with the kind of document it \
comes from. A sentence may attribute what a passage says to that document's author: the fund's manager for a manager \
report, the adviser for the outlook deck. Return one verdict per sentence, by its index, with a one-line reason."""

CHART_READER = """You read one exhibit from an investment outlook slide so its values can be checked by a person. \
Report what is drawn, nothing more. Give the chart's title as printed, the unit of the value axis (for example "%"), \
the lowest and highest labelled values on the value axis (null if there is no axis), and each series with its points. \
Set printed to true only when the value is written on the chart as a data label; set it to false when you estimated it \
from the axis, and then give it to one decimal place. For a line chart give at most eight points per series, always \
including the first and the last. If the image is not a data chart, set is_chart to false and return no series."""


# ---------- evidence ----------

def _passages(doc: Doc, query: str, llm: LLM) -> tuple[list[Evidence], str]:
    chunks = doc.chunks()
    keep, method = search.rank([c.text for c in chunks], query, llm, PASSAGES)
    return [Evidence("", chunks[i].text, chunks[i].source, "manager_report") for i in keep], method


def _prior_passages(prior: Prior | None, name: str) -> list[Evidence]:
    """What last quarter's report said about a fund: allowed only for an explicit comparison."""
    out = []
    for page, paras in enumerate(prior.pages if prior else [], start=1):
        out += [Evidence("", f"[prior quarter report] {p}", Source(prior.file, page=page), "prior_report")
                for p in paras if norm(name) in norm(p) and len(p) > 80]
    return out[:4]


def _agree(a: float, b: float, tolerance: float) -> bool:
    return abs(a - b) <= max(tolerance, 0.02 * abs(a))


def _shown(value: float, unit: str) -> str:
    if unit.startswith("$"):  # "$ / month" reads as "$3,400 / month"
        return f"${value:,.10g}{unit[1:]}".rstrip()
    return f"{value:,.10g}" + (unit if unit.startswith("%") else f" {unit}".rstrip())  # "65% cumulative"


def _unit(text: str) -> str:
    """The unit's symbol alone. A model words the same axis differently from one reading to the next
    ("%" and "% cumulative", "$" and "$ / month"), and that wording would otherwise change the printed figure."""
    text = text.strip()
    if text.startswith("%") or "percent" in text.lower():
        return "%"
    if text.startswith("$") and not re.search(r"(?i)\b(?:k|m|mm|bn|thousand|million|billion|trillion)\b", text):
        return "$"
    return text


def _display(value: float, unit: str, decimal: bool) -> str:
    """As printed in the Market Update: where an exhibit shows tenths, a whole percentage is "1.0%", not "1%"."""
    return f"{value:,.1f}{unit}" if decimal and unit.startswith("%") and float(value).is_integer() else _shown(value, unit)


def read_charts(slides: list[Slide], deck: str, llm: LLM, tolerance: float) -> tuple[list[Evidence], list[Issue]]:
    """Keep the short series or the endpoints of a longer series, subject to corroboration."""
    out: list[Evidence] = []
    issues: list[Issue] = []
    charts = [(slide, n, image) for slide in slides for n, image in enumerate(slide.images, start=1) if image[1] in IMAGE_TYPES]
    readers = list(dict.fromkeys([llm.primary(), llm.other()]))  # one provider twice would not be a second opinion
    read = lambda job: llm.ask(f"read chart, slide {job[0][0].number}", CHART_READER, [job[0][2]], CHART, job[1], "high")  # noqa: E731
    with ThreadPoolExecutor(WORKERS) as pool:  # the readings are independent, and each takes many seconds
        answers = iter(list(pool.map(read, [(c, r) for c in charts for r in readers])))
    for slide, n, _ in charts:
        first, other = next(answers), (next(answers) if len(readers) == 2 else None)
        reading = next((r for r in (first, other) if r and r["is_chart"]), None)
        if reading is None:
            continue
        both = len(readers) == 2
        if both and not (first and other and first["is_chart"] and other["is_chart"]):
            issues.append(Issue("warning", "chart_not_corroborated",
                                f"Slide {slide.number}, exhibit {n}: two chart readings were unavailable.",
                                "Market Update", sources=[Source(deck, slide=slide.number)]))
            continue
        # two readers title a lone series differently ("Returns" / "Returns (net)"): with one series each, the label is enough
        lone = both and len(first["series"]) == len(other["series"]) == 1
        series_key = lambda s: "" if lone else canonical(s["name"])[0]  # noqa: E731
        check = {(series_key(s), canonical(p["label"])[0]): p
                 for s in (other["series"] if both else []) for p in s["points"]}
        lo, hi, unit, dropped = reading["axis_min"], reading["axis_max"], _unit(reading["unit"]), 0
        for s in reading["series"]:
            # Pick before filtering. An unconfirmed endpoint cannot silently become an interior point.
            points = s["points"]
            for p in _selected(points):
                match = check.get((series_key(s), canonical(p["label"])[0]))
                estimated = not p["printed"] or (match is not None and not match["printed"])
                v = round(p["value"], 1) if estimated else p["value"]
                inside = lo is None or hi is None or lo - 0.01 * (hi - lo) <= v <= hi + 0.01 * (hi - lo)
                corroborated = match is not None and (
                    _agree(v, match["value"], tolerance) if estimated else v == match["value"])
                if not inside or (both and not corroborated):
                    dropped += 1
                    continue
                point = ChartPoint(reading["title"], s["name"], p["label"], v, unit, estimated, n, len(readers))
                out.append(point.evidence(deck, slide.number))
        if dropped:
            issues.append(Issue("warning", "chart_points_dropped", f"Slide {slide.number}, “{reading['title']}”: {dropped} "
                                "selected chart value(s) were left out because they could not be corroborated or fell "
                                "outside the chart's axis.", "Market Update",
                                sources=[Source(deck, slide=slide.number, note=f"exhibit {n}")]))
    return out, issues


def _selected(points: list) -> list:
    """Every point of a short series; the first and last of a longer one."""
    return points if len(points) <= 4 else [points[0], points[-1]]


def chart_data(slides: list[Slide], deck: str) -> list[Evidence]:
    """Points from native chart objects, whose numbers are stored in the deck and need no model."""
    return [ChartPoint(chart["title"], name, label, value, chart["unit"], False, n, 0).evidence(deck, slide.number)
            for slide in slides for n, chart in enumerate(slide.charts, start=1)
            for name, points in chart["series"] for label, value in _selected(points)]


def replay_charts(snapshot: dict, deck: str, deck_hash: str, slides: list[Slide]) -> list[Evidence]:
    """Validate a versioned replay and rebind locators to the deck in the new input folder."""
    if not isinstance(snapshot, dict) or snapshot.get("version") != 1:
        raise ValueError("unsupported chart evidence format")
    if snapshot.get("deck_sha256") != deck_hash:
        raise ValueError("the selected deck does not match the saved SHA-256")
    readings = snapshot.get("readings")
    if not isinstance(readings, list) or not readings:
        raise ValueError("the chart evidence contains no readings")
    exhibit_counts = {s.number: len(s.images) for s in slides}
    points, seen = [], set()
    try:
        for row in readings:
            number = row["slide"]
            point = ChartPoint(**row["point"])
            if type(number) is not int or type(point.exhibit) is not int or not (
                1 <= point.exhibit <= exhibit_counts.get(number, 0)
            ):
                raise ValueError("a chart slide or exhibit no longer exists")
            if (type(point.value) not in (int, float) or not isfinite(point.value)
                    or type(point.estimated) is not bool or type(point.readers) is not int or point.readers not in (1, 2)
                    or not isinstance(point.unit, str)
                    or not all(isinstance(x, str) and x.strip() for x in (point.title, point.series, point.label))):
                raise ValueError("invalid chart reading")
            key = number, point.exhibit, norm(point.series), norm(point.label)
            if key in seen:
                raise ValueError("duplicate chart reading")
            seen.add(key)
            points.append(point.evidence(deck, number))
    except (TypeError, KeyError) as exc:
        raise ValueError("malformed chart evidence") from exc
    return points


def readings_sentence(readings: list[tuple[str, bool, str]], also: bool = False) -> str:
    """The plain sentence that states chart readings when no model-written prose carries them."""
    return f"The deck's exhibits {'also ' if also else ''}show " + "; ".join(
        f"{what}, at {'~' * estimated}{marker}" for what, estimated, marker in readings) + "."


def _state_readings(readings: list[Evidence], also: bool = False) -> str:
    return readings_sentence([(f"{e.point.series}, {e.point.label}", e.point.estimated, mark(e.cid, e.shown.lstrip("~")))
                   for e in readings], also)


def _chart_claims(draft: Draft, section: Section, readings: list[Evidence]) -> list[Issue]:
    """Choose the readings the Market Update states, give each a claim, and ask for one confirmation per exhibit.
    Readings that are not stated stay in chart-evidence.json and never reach the report."""
    issues = []
    for src in dict.fromkeys(e.source for e in readings):
        group = [e for e in readings if e.source == src and e.point is not None]
        if not group:
            continue
        # Chosen by rule, so two runs state the same figures: along a time axis the latest reading of each series;
        # across categories every selected reading of the first series.
        over_time = all(PERIOD.fullmatch(e.point.label.strip()) for e in group)
        last = {e.point.series: e for e in group}
        decimal = any(not float(e.point.value).is_integer() for e in group)
        reviewed = {}  # per series, so its name is printed once
        for e in group:
            e.headline = last[e.point.series] is e if over_time else e.point.series == group[0].point.series
            if not e.headline:
                continue
            point = e.point
            display = _display(point.value, point.unit, decimal)
            e.cid, e.shown = f"c{len(draft.claims) + 1}", ("~" if point.estimated else "") + display
            draft.claims.append(Claim(e.cid, section.title, "chart", f"{point.title}: {point.series}, {point.label}",
                                      point.value, [src], display=display))
            reviewed.setdefault(point.series, []).append(f"{point.label} {'approx. ' if point.estimated else ''}{display}")
        issues.append(Issue("warning", "chart_value", f"Confirm against slide {src.slide} of the deck ({src.note}): "
                            + "; ".join(f"{s}: " + ", ".join(v) for s, v in reviewed.items()) + ".",
                            section.title, needs_ack=True, sources=[src]))
    return issues


def _date_exhibits(draft: Draft, section: Section, readings: list[Evidence], quarter, wording: str) -> list[Issue]:
    """Where a time-axis exhibit's latest stated point is earlier than the reporting quarter, say so in the report and
    tell the reviewer: a deck carried over from last quarter otherwise reads as current."""
    old = {}
    for e in readings:
        m = re.fullmatch(r"(?:([1-4])Q(\d{2})|(\d{2})Q([1-4]))", e.point.label.strip()) if e.headline and e.point else None
        if m:
            q, yy = int(m.group(1) or m.group(4)), int(m.group(2) or m.group(3))
            if (2000 + yy, q) < (quarter.year, quarter.q):
                old.setdefault(f"{q}Q{yy:02d}", []).append(e.source)
    if not old:
        return []
    periods, sources = " and ".join(sorted(old)), list(dict.fromkeys(s for group in old.values() for s in group))
    cid, said = f"c{len(draft.claims) + 1}", wording.format(periods=periods)
    draft.claims.append(Claim(cid, section.title, "template", "dates of the deck's exhibits", None, sources, verified=True, display=said))
    section.blocks.append(Block("note", mark(cid, said), origin="template", id=f"b{len(list(draft.blocks())) + 1}n"))
    slides = ", ".join(str(s.slide) for s in sources)
    return [Issue("warning", "market_dated", f"The exhibits on slide(s) {slides} end at {periods}, earlier than {quarter.code}. "
                  "The Market Update says so; check that this is the current deck.", section.title, sources=sources)]


# ---------- the writer-judge loop ----------

class Loop(TypedDict, total=False):
    task: str
    names: str  # text whose words count as known proper names (the subject's own name)
    evidence: list[Evidence]
    sentences: list[dict]
    problems: dict[int, str]
    revision: int
    trail: list[str]


def _numbers(text: str) -> set[str]:
    return {m.replace(",", "").rstrip("0").rstrip(".") if "." in m else m.replace(",", "") for m in NUMBER.findall(text)}


def gate_problem(sentence: dict, evidence: dict[str, Evidence], names: str, qualitative: bool = False) -> str | None:
    """Deterministic gate: the cited passages must contain every number and proper name in the sentence."""
    cited = [evidence[i] for i in sentence["evidence"] if i in evidence]
    if not cited or len(cited) != len(sentence["evidence"]):
        return "it cites no evidence, or an id that does not exist"
    if qualitative:
        # Market prose never types a figure. It places a chart reading by id and code prints the confirmed value.
        # It may copy the label of a reading it places ("3-Yr", "25Q4"), so the reader can tell the period.
        if bad := [i for i in FIGURE_REF.findall(sentence["text"]) if i not in evidence or not evidence[i].headline]:
            return f"{', '.join(bad)} is not a required chart reading; only those can be placed as [[id]]"
        bare = FIGURE_REF.sub("", sentence["text"])
        for point in (evidence[i].point for i in FIGURE_REF.findall(sentence["text"]) if evidence[i].point):
            bare = bare.replace(point.label, "").replace(point.series, "")
        if MARKET_FIGURE.search(bare):
            return "it types a figure; place a chart reading as [[id]] or describe the point in words without figures"
        sentence = sentence | {"text": FIGURE_REF.sub("", sentence["text"])}
    support = " ".join(e.text for e in cited)
    missing = _numbers(sentence["text"]) - _numbers(support)
    if missing:
        return f"the figure(s) {', '.join(sorted(missing))} are not printed in the cited passages"
    known = set(search.tokens(support + " " + names)) | COMMON
    words = re.findall(r"(?<!^)(?<![.!?] )\b[A-Z][A-Za-z0-9]+", sentence["text"])
    unknown = [w for w in words if w.lower() not in known]
    if unknown:
        return f"the name(s) {', '.join(unknown)} do not appear in the cited passages"
    if not qualitative and any("estimated from the axis" in e.text for e in cited) and _numbers(sentence["text"]) and \
            "approximately" not in sentence["text"].lower():
        return "it uses a value estimated from a chart axis without saying 'approximately'"
    return None


def _write_check_judge(llm: LLM, purpose: str, qualitative: bool):
    judge_with = llm.other()

    def listing(state: Loop) -> str:
        return "\n".join(f"[{e.id}] {e.text}" for e in state["evidence"])

    def write(state: Loop) -> Loop:
        parts = [state["task"], "Evidence:\n" + listing(state)]
        if state.get("problems"):
            parts.append("Your previous draft:\n" + "\n".join(f"{i}. {s['text']}" for i, s in enumerate(state["sentences"])) +
                         "\n\nThese sentences were rejected. Rewrite each so the cited passages support it, or drop it:\n" +
                         "\n".join(f"{i}. {why}" for i, why in sorted(state["problems"].items())))
        answer = llm.ask(f"{purpose}: write", WRITER, parts, SENTENCES)
        return {"sentences": answer["sentences"] if answer else [], "revision": state.get("revision", -1) + 1}

    def check(state: Loop) -> Loop:
        by_id = {e.id: e for e in state["evidence"]}
        for s in state["sentences"]:  # a placed reading is cited evidence, whether or not the writer listed it
            s["evidence"] = list(dict.fromkeys(s["evidence"] + FIGURE_REF.findall(s["text"])))
        printed = lambda text: FIGURE_REF.sub(lambda m: by_id[m[1]].shown, text)  # noqa: E731
        problems = {i: why for i, s in enumerate(state["sentences"])
                    if (why := gate_problem(s, by_id, state["names"], qualitative))}
        passing = [i for i in range(len(state["sentences"])) if i not in problems]
        if passing:
            body = "\n\n".join(f"Sentence {i}: {printed(state['sentences'][i]['text'])}\nCited passages:\n" + "\n".join(
                f"- [{by_id[e].kind.replace('_', ' ')}] {by_id[e].text}" for e in state["sentences"][i]["evidence"]) for i in passing)
            answer = llm.ask(f"{purpose}: judge", JUDGE, [body], VERDICTS, judge_with)
            verdicts = {v["index"]: v for v in (answer or {}).get("verdicts", [])}
            for i in passing:  # no verdict counts as not supported: the judge must positively pass a sentence
                v = verdicts.get(i)
                if not v or not v["supported"]:
                    problems[i] = "the judge found it unsupported: " + (v["reason"] if v else "no verdict returned")
        if qualitative:  # every reading code chose must be placed, once
            placed = [i for n, s in enumerate(state["sentences"]) if n not in problems for i in FIGURE_REF.findall(s["text"])]
            issues = [f"[[{e.id}]] is placed {placed.count(e.id)} times" for e in state["evidence"]
                      if e.headline and placed.count(e.id) != 1]
            if issues:
                problems[len(state["sentences"])] = "each required chart reading must be placed exactly once: " + "; ".join(issues)
        trail = state.get("trail", []) + [f"draft {state['revision'] + 1}: {len(state['sentences'])} sentence(s), "
                                          f"{len(problems)} rejected" + "".join(f"; [{i}] {w}" for i, w in sorted(problems.items()))]
        return {"problems": problems, "trail": trail}

    def route(state: Loop) -> str:
        return "write" if state["problems"] and state["revision"] < MAX_REVISIONS else END

    g = StateGraph(Loop)
    g.add_node("write", write)
    g.add_node("check", check)
    g.add_edge(START, "write")
    g.add_edge("write", "check")
    g.add_conditional_edges("check", route, {"write": "write", END: END})
    return g.compile()


def _compose(llm: LLM, purpose: str, task: str, names: str, evidence: list[Evidence],
             qualitative: bool = False) -> tuple[list[dict], list[str]]:
    """Run the loop; return the sentences that passed both gates, and the trail of what happened."""
    for i, e in enumerate(evidence, start=1):
        e.id = f"e{i}"
    final = _write_check_judge(llm, purpose, qualitative).invoke({"task": task, "names": names, "evidence": evidence})
    return [s for i, s in enumerate(final["sentences"]) if i not in final["problems"]], final.get("trail", [])


# ---------- filling the slots ----------

# Standing text when a paragraph cannot be written: (no source document, no model key, what the document is called).
STANDING = {"fund_commentary": ("no_manager_report", "no_model_commentary", "manager report"),
            "strategy": ("no_strategy_document", "no_model_strategy", "strategy document"),
            "market": ("no_deck", "no_model_market", "market outlook deck")}
FUND_QUERY = "assets that drove performance valuation appreciation leasing occupancy sale income"
STRATEGY_QUERY = "fund strategy target markets property type pipeline"


@dataclass
class Job:
    """One paragraph to write: everything the loop needs, gathered before any model is called."""
    block: object
    purpose: str
    task: str
    evidence: list[Evidence]
    method: str
    source: str
    qualitative: bool = False  # the prose types no figure: chart readings are placed by id and printed by code


def _fund_task(subject: str, roles: list[str]) -> str:
    return (f"Subject: {subject}. It is featured this Quarter as the Portfolio's {' and '.join(roles)}. Its returns, market "
            "value and dollar contribution are already printed from the client's accounting data, so do not restate fund-level "
            "returns, net asset value or dollar totals. Write two to four sentences on what drove the Fund's result at the "
            "asset level: the named assets, valuation changes, leasing and sales the manager reports. Call it \"the Fund\". "
            "Passages marked [prior quarter report] describe last quarter and may be used only for an explicit comparison "
            "with last quarter.")


def _strategy_task(subject: str) -> str:
    return (f"Subject: {subject}, a commitment approved this Quarter that had not closed or funded by Quarter-end. The "
            "commitment amount and approval date are already printed, so do not restate them. Write one or two sentences "
            "describing the fund's strategy: its sector, its style, and what it will invest in. Call it \"the Fund\".")


def _market_task(facts: Facts) -> str:
    sectors = [k for k, v in sorted(facts.property_mix, key=lambda kv: -(kv[1].value or 0)) if v.value][:3]
    return ("Write the Market Update: a concise condensation of the adviser's house-view deck for this client, in two "
            "paragraphs of three or four sentences each. Give most weight to what matters for a portfolio whose largest "
            f"property-type exposures are {', '.join(sectors) or 'diversified'}. Summarize the direction and context of "
            "the deck's market signals, and state the key figures from the chart readings inline, as an adviser's letter "
            "does. Never type a digit, date, amount or spelled-out number yourself. Where a chart figure belongs, write "
            "that reading's evidence id in double square brackets, for example \"returned [[e41]] over the trailing "
            "year\"; the report prints the confirmed value there with its unit, and marks an estimate with ~, so add "
            "neither a unit nor \"approximately\". The chart readings in the evidence are the required readings: place "
            "every one of them, each exactly once, and place nothing else this way. Do not compare market indices with the "
            "client's portfolio or benchmark. Capitalization rates and values move inversely. Keep sentences short: at "
            "most two chart readings in a sentence. Where a passage gives returns over several horizons, name each "
            "horizon by copying that reading's label exactly as the evidence gives it, in brackets after the reading, for "
            "example \"[[e41]] (3-Yr)\". Use brackets for nothing else: name a series or category in plain words, and "
            "give a latest reading no label. Say nothing about the client's own holdings. Close with one sentence on "
            "the risks the deck names.")


def narrate(draft: Draft, facts: Facts, docs: list[Doc], slides: list[Slide], deck: str | None, prior: Prior | None,
            llm: LLM, template: dict, points: list[Evidence]) -> tuple[list[Issue], list[dict]]:
    """Fill every slot block in place. Returns reviewer issues and a per-paragraph record of how it was written."""
    text, issues, record, jobs = template["text"], [], [], []
    by_fund = {d.fund: d for d in docs if d.fund}
    section_of = {b.id: s.title for s in draft.sections for b in s.blocks}
    if points:
        section = next(s for s in draft.sections if s.key == "market")
        issues += _chart_claims(draft, section, points)
        issues += _date_exhibits(draft, section, points, facts.quarter, text["market_dated"])
    headline = [e for e in points if e.headline]

    def standing(block, key: str, status: str, **kw) -> None:
        # A statement that something is absent or was not written is a claim too: it points at the document on
        # file, or at the run's inventory of the inputs folder when no document was found.
        cid, said = f"c{len(draft.claims) + 1}", text[key].format(**kw)
        source = Source(kw["source"]) if kw.get("source") else Source("inventory.json", note="the run's record of every file found; none matched")
        draft.claims.append(Claim(cid, section_of[block.id], "template", key.replace("_", " "), None, [source], verified=True, display=said))
        block.text, block.status, block.origin = mark(cid, said), status, "template"

    if not llm.primary():
        issues.append(Issue("warning", "no_model", "No API key is set (ANTHROPIC_API_KEY or OPENAI_API_KEY), so the manager "
                            "commentary, strategy descriptions and market commentary were not written. Every figure, "
                            "selection and compliance result is complete."))

    # 1. Decide, per paragraph, whether it can be written and from what evidence.
    for block in (b for b in draft.blocks() if b.slot and b.status == "pending"):
        kind, subject = block.slot["type"], block.slot["subject"]
        no_source, no_model, called = STANDING[kind]
        doc = by_fund.get(subject)
        source = deck if kind == "market" else doc.rel if doc else None
        if not source:
            standing(block, no_source, "unavailable")
            if kind != "market":  # a missing deck is already reported by discovery
                issues.append(Issue("warning", "document_missing", f"No {called} was found for {subject}; the report says so "
                                    "and gives no narrative detail for it.", section_of[block.id]))
        elif not llm.primary():
            standing(block, no_model, "unavailable", source=source)
            if kind == "market" and headline:  # readings that need no model (stored chart data, a replay) are still stated
                block.text += " " + _state_readings(headline)
        elif kind == "fund_commentary":
            evidence, method = _passages(doc, f"{subject} {FUND_QUERY}", llm)
            roles = next(f.roles for f in facts.funds if f.name == subject)
            jobs.append(Job(block, f"Manager commentary, {subject}", _fund_task(subject, roles),
                            evidence + _prior_passages(prior, subject), method, source))
        elif kind == "strategy":
            evidence, method = _passages(doc, f"{subject} {STRATEGY_QUERY}", llm)
            jobs.append(Job(block, f"Strategy description, {subject}", _strategy_task(subject), evidence, method, source))
        else:
            lines = [Evidence("", f"Slide {s.number} “{s.title}”: {line.lstrip('• ').strip()}", Source(deck, slide=s.number), "deck")
                     for s in slides for line in s.text.splitlines() if line.strip() and line.strip() != s.title]
            jobs.append(Job(block, "Market Update", _market_task(facts), lines + headline,
                            "all deck text and agreed chart readings", source, True))

    # 2. Write them side by side: each paragraph is an independent write-check-judge loop.
    def compose(job: Job):
        try:
            return _compose(llm, job.purpose, job.task, job.block.slot["subject"], job.evidence, job.qualitative)
        except Exception as exc:  # one paragraph failing must not cost the reviewer the whole draft
            return [], [f"stopped by an internal error: {type(exc).__name__}: {exc}"]

    with ThreadPoolExecutor(WORKERS) as pool:
        results = list(pool.map(compose, jobs))

    # 3. Apply the results in report order, so claim ids do not depend on which call returned first.
    for job, (sentences, trail) in zip(jobs, results):
        block, section = job.block, section_of[job.block.id]
        record.append({"block": block.id, "paragraph": job.purpose, "passages": len(job.evidence), "selection": job.method,
                       "accepted": len(sentences), "trail": trail})
        if not sentences:
            standing(block, "narrative_withheld", "withheld", source=job.source)
            issues.append(Issue("warning", "narrative_withheld", f"{job.purpose}: no drafted sentence passed verification, so "
                                "the paragraph is withheld.", section))
            if job.qualitative and headline:  # the figures are stated whatever became of the prose
                block.text += " " + _state_readings(headline)
            continue
        by_id, parts = {e.id: e for e in job.evidence}, []
        for s in sentences:
            cited = [by_id[i] for i in s["evidence"]]
            kind = "deck" if job.purpose == "Market Update" else cited[0].kind
            cid = f"c{len(draft.claims) + 1}"
            pieces = FIGURE_REF.split(s["text"])  # prose, reading id, prose, ...: each reading keeps its own chart claim
            draft.claims.append(Claim(cid, section, kind, "supported by: " + " ¦ ".join(e.text for e in cited), None,
                                      list(dict.fromkeys(e.source for e in cited)), verified=True,
                                      display="".join(by_id[p].shown if i % 2 else p for i, p in enumerate(pieces))))
            placed = "".join("~" * by_id[p].point.estimated + mark(by_id[p].cid, by_id[p].shown.lstrip("~")) if i % 2
                             else mark(cid, p) if p else "" for i, p in enumerate(pieces))
            parts.append(("\n\n" if s["starts_paragraph"] and parts else " " if parts else "") + placed)
        # A required reading the accepted sentences did not place is stated plainly, so the prose always carries the
        # same figures whatever the model wrote.
        used = {i for s in sentences for i in FIGURE_REF.findall(s["text"])}
        if left := [e for e in job.evidence if e.headline and e.id not in used]:
            parts.append(" " + _state_readings(left, also=True))
        block.text, block.status = "".join(parts), "ok"
    return issues, record
