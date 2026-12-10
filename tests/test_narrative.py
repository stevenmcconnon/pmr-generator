from types import SimpleNamespace
"""The writer-judge loop and the chart cross-check, driven by a scripted stand-in for the model."""

from pmr import narrative
from pmr.contracts import Source
from pmr.documents import Slide
from pmr.llm import LLM

E = narrative.Evidence
PASSAGE = "Gateway Logistics Center (Dallas) was marked up following lease-up to 97% occupancy."


class Scripted(LLM):
    """Answers from a script instead of the network, and records what it was asked."""

    def __init__(self, tmp_path, answers, keys=("anthropic", "openai")):
        super().__init__(tmp_path / "cache", {"anthropic": "a", "openai": "o", "embedding": "e"})
        self.answers, self.keys, self.asked = answers, keys, []

    def has(self, provider):
        return provider in self.keys

    def ask(self, purpose, system, parts, schema, provider="anthropic", effort="medium"):
        self.asked.append((purpose, provider))
        return self.answers(purpose, provider, parts, len(self.asked))


def _sentence(text):
    return {"text": text, "evidence": ["e1"], "starts_paragraph": False}


def test_code_gate_rejects_numbers_and_names_not_in_the_cited_passage():
    ev = {"e1": E("e1", PASSAGE, Source("r.pdf", page=1), "manager_report")}
    ok = narrative.gate_problem(_sentence("Gateway Logistics Center in Dallas reached 97% occupancy."), ev, "Redwood")
    assert ok is None
    assert "98" in narrative.gate_problem(_sentence("Gateway Logistics Center reached 98% occupancy."), ev, "Redwood")
    assert "Houston" in narrative.gate_problem(_sentence("The Houston asset was marked up."), ev, "Redwood")
    assert narrative.gate_problem({"text": "Values rose.", "evidence": [], "starts_paragraph": False}, ev, "Redwood")


def test_loop_revises_then_accepts_and_the_judge_is_the_other_provider(tmp_path):
    def answers(purpose, provider, parts, n):
        if purpose.endswith("write"):
            wrong = "previous draft" not in " ".join(parts)
            return {"sentences": [_sentence("Gateway Logistics Center reached 99% occupancy." if wrong else
                                            "Gateway Logistics Center was marked up after lease-up to 97% occupancy.")]}
        return {"verdicts": [{"index": 0, "supported": True, "reason": "stated"}]}

    llm = Scripted(tmp_path, answers)
    kept, trail = narrative._compose(llm, "t", "task", "Redwood", [E("", PASSAGE, Source("r.pdf", page=1), "manager_report")])
    assert [s["text"] for s in kept] == ["Gateway Logistics Center was marked up after lease-up to 97% occupancy."]
    assert len(trail) == 2 and "99" in trail[0]
    assert ("t: judge", "openai") in llm.asked  # an independent model judges what Claude wrote


def test_loop_drops_what_the_judge_rejects_and_gives_up_after_two_revisions(tmp_path):
    def answers(purpose, provider, parts, n):
        if purpose.endswith("write"):
            return {"sentences": [_sentence("Gateway Logistics Center was marked up because rents surged.")]}
        return {"verdicts": [{"index": 0, "supported": False, "reason": "no cause is given"}]}

    llm = Scripted(tmp_path, answers)
    kept, trail = narrative._compose(llm, "t", "task", "Redwood", [E("", PASSAGE, Source("r.pdf", page=1), "manager_report")])
    assert kept == [] and len(trail) == 1 + narrative.MAX_REVISIONS


def _chart(office):
    return {"is_chart": True, "title": "Cap rates", "unit": "%", "axis_min": 4.0, "axis_max": 9.0, "series": [
        {"name": "Office", "points": [{"label": "24Q4", "value": 7.1, "printed": False}, {"label": "25Q4", "value": office, "printed": False}]},
        {"name": "Industrial", "points": [{"label": "25Q4", "value": 12.0, "printed": False}]}]}


def test_chart_points_survive_only_when_two_models_agree_and_sit_on_the_axis(tmp_path):
    slides = [Slide(9, "Office", "Office", [(b"png", "image/png")])]
    agree = Scripted(tmp_path, lambda purpose, provider, parts, n: _chart(7.7 if provider == "anthropic" else 7.8))
    evidence, issues = narrative.read_charts(slides, "deck.pptx", agree, 0.15)
    texts = [e.text for e in evidence]
    assert any("Office, 25Q4: 7.7% (estimated from the axis)" in t for t in texts)
    assert not any("Industrial" in t for t in texts) and issues[0].code == "chart_points_dropped"  # 12.0 is off the axis
    assert evidence[0].source.slide == 9 and "two models" in evidence[0].source.note

    disagree = Scripted(tmp_path, lambda purpose, provider, parts, n: _chart(7.7 if provider == "anthropic" else 6.9))
    evidence, _ = narrative.read_charts(slides, "deck.pptx", disagree, 0.15)
    assert not any("25Q4: 7.7" in e.text for e in evidence)


def test_a_lone_series_named_differently_by_each_reader_still_agrees(tmp_path):
    """Found on a generated deck: both models read 0.6 / 2.7 / -1.1, but one called the series 'Returns (net)'."""
    reading = lambda name: {"is_chart": True, "title": "Fund returns", "unit": "%", "axis_min": -2, "axis_max": 4, "series": [  # noqa: E731
        {"name": name, "points": [{"label": "1-Year", "value": 2.7, "printed": True}]}]}
    llm = Scripted(tmp_path, lambda purpose, provider, parts, n: reading("Returns" if provider == "anthropic" else "Returns (net)"))
    evidence, issues = narrative.read_charts([Slide(3, "Returns", "Returns", [(b"png", "image/png")])], "deck.pptx", llm, 0.15)
    assert any("1-Year: 2.7%" in e.text for e in evidence) and not issues


def test_market_prose_places_chart_readings_by_id_and_never_types_a_figure():
    reading = E("e2", "Slide 3 exhibit — Office, 25Q4: 7.7%", Source("deck.pptx", slide=3), "chart", cid="c9", shown="~7.7%", headline=True)
    ev = {"e1": E("e1", "Office cap rates were 7.7%.", Source("deck.pptx", slide=3), "deck"), "e2": reading}
    check = lambda text, ids=("e1", "e2"): narrative.gate_problem(  # noqa: E731
        {"text": text, "evidence": list(ids), "starts_paragraph": False}, ev, "Market", qualitative=True)
    for typed in ("Office cap rates were 7.7%.", "Office cap rates were around eight percent."):
        assert "types a figure" in check(typed)
    assert "not a required chart reading" in check("Office cap rates were [[e1]].")  # deck text is not a confirmed reading
    assert check("Office cap rates were [[e2]].") is None and check("Office cap rates were elevated.") is None
    reading.point = SimpleNamespace(label="25Q4", series="Office")  # a placed reading's own label may be copied to name its period
    assert check("Office cap rates were [[e2]] (25Q4).") is None and "types a figure" in check("Office cap rates were [[e2]] (24Q4).")


def test_chart_selection_never_substitutes_an_interior_point_for_a_missing_endpoint(tmp_path):
    def answer(purpose, provider, parts, n):
        reading = _chart(7.7)
        points = [{"label": str(2020 + i), "value": 5.0 + 0.2 * i, "printed": False} for i in range(6)]
        if provider == "openai":
            points[-1]["value"] = 8.0
        reading["series"] = [{"name": "Office", "points": points}]
        return reading

    llm = Scripted(tmp_path, answer)
    slides = [Slide(9, "Office", "Office", [(b"png", "image/png")])]
    evidence, issues = narrative.read_charts(slides, "deck.pptx", llm, 0.15)
    assert [e.point.label for e in evidence] == ["2020"]
    assert [i.code for i in issues] == ["chart_points_dropped"]
    llm.answers = lambda purpose, provider, parts, n: _chart(7.7) if provider == "anthropic" else None
    evidence, issues = narrative.read_charts(slides, "deck.pptx", llm, 0.15)
    assert not evidence and [i.code for i in issues] == ["chart_not_corroborated"]


def test_an_exhibit_that_ends_before_the_reporting_quarter_is_dated_in_the_report():
    """From the 1Q26 rerun: the deck's charts were last quarter's, and the report stated their figures as current."""
    from pmr.contracts import Quarter
    from pmr.report import Draft, Section
    section = Section("market", "Market Update", 1, False, [])
    draft = Draft("Client", "C", "1Q26", "First Quarter 2026", {}, [section])
    point = lambda label: narrative.ChartPoint("Cap rates", "Office", label, 7.7, "%", True, 1, 2)  # noqa: E731
    readings = [narrative.Evidence("e1", "", Source("deck.pptx", slide=9), "chart", point("25Q4"), headline=True),
                narrative.Evidence("e2", "", Source("deck.pptx", slide=8), "chart", point("4Q25"), headline=True)]
    issues = narrative._date_exhibits(draft, section, readings, Quarter.parse("1Q26"), "Exhibits end at {periods}.")
    assert issues[0].code == "market_dated" and "4Q25" in issues[0].message and "Exhibits end at 4Q25." in section.blocks[-1].text
    assert narrative._date_exhibits(draft, section, readings, Quarter.parse("4Q25"), "x {periods}") == []  # current: nothing said
