"""Resolve fund and client labels across documents with explicit rules (SPEC §1.14).

Two labels are the same entity only when their canonical keys are equal. A near match is
reported for human review and never merged: a wrong merge is worse than an unresolved case.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

LEGAL_SUFFIXES = {"lp", "llc", "ltd", "inc", "plc", "llp", "gmbh", "sarl", "the"}
ABBREVIATIONS = {"fd": "fund", "ptnrs": "partners", "mgmt": "management", "intl": "international", "&": "and"}
NUMBER_WORDS = {w: str(i) for i, w in enumerate(
    "one two three four five six seven eight nine ten eleven twelve".split(), start=1)}
_ROMAN = {"i": 1, "v": 5, "x": 10}


def _roman(token: str) -> str | None:
    """'iii' -> '3'. Only i/v/x, so ordinary words are not mistaken for numerals."""
    if not re.fullmatch(r"x{0,3}(ix|iv|v?i{0,3})", token) or not token:
        return None
    total = 0
    for a, b in zip(token, token[1:] + " "):
        total += -_ROMAN[a] if _ROMAN.get(b, 0) > _ROMAN[a] else _ROMAN[a]
    return str(total)


def canonical(label: str) -> tuple[str, list[str]]:
    """Canonical key for a label and the names of the rules that changed it."""
    rules: list[str] = []
    text = unicodedata.normalize("NFKD", label).encode("ascii", "ignore").decode().casefold()
    text = text.replace("&", " and ").replace(".", "")  # 'U.S.' -> 'us', 'L.P.' -> 'lp'
    tokens = re.sub(r"[^a-z0-9]+", " ", text).split()
    out: list[str] = []
    for i, tok in enumerate(tokens):
        if tok in LEGAL_SUFFIXES:
            rules.append(f"dropped legal suffix '{tok}'")
        elif tok in ABBREVIATIONS:
            rules.append(f"expanded '{tok}'")
            out.append(ABBREVIATIONS[tok])
        elif tok in NUMBER_WORDS:
            rules.append(f"number word '{tok}' -> {NUMBER_WORDS[tok]}")
            out.append(NUMBER_WORDS[tok])
        elif i > 0 and _roman(tok):
            rules.append(f"roman numeral '{tok}' -> {_roman(tok)}")
            out.append(_roman(tok))
        else:
            out.append(tok)
    return " ".join(out), rules


@dataclass
class Match:
    label: str
    where: str  # where the label was seen, e.g. "manager_reports/x.pdf footer"
    key: str
    entity: str | None
    status: str  # exact | rule | override | ambiguous | none
    reason: str


@dataclass
class Resolver:
    """Maps labels onto a fixed list of canonical names (the flash's fund names, for example)."""

    entities: list[str]
    overrides: dict[str, str] = field(default_factory=dict)  # reviewer-confirmed: canonical key -> entity
    trace: list[Match] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._by_key: dict[str, list[str]] = {}
        for e in self.entities:
            self._by_key.setdefault(canonical(e)[0], []).append(e)

    def resolve(self, label: str, where: str, record: bool = True) -> Match:
        key, rules = canonical(label)
        hits = self._by_key.get(key, [])
        if key in self.overrides:
            m = Match(label, where, key, self.overrides[key], "override", "confirmed by a reviewer")
        elif len(hits) == 1:
            exact = label.strip() == hits[0]
            both = rules + [f"{r} (in '{hits[0]}')" for r in canonical(hits[0])[1]]
            m = Match(label, where, key, hits[0], "exact" if exact else "rule",
                      "identical label" if exact else "; ".join(both) or "case, spacing or punctuation only")
        elif len(hits) > 1:
            m = Match(label, where, key, None, "ambiguous", f"key matches several entities: {', '.join(hits)}")
        else:
            near = self._near(key)
            m = Match(label, where, key, None, "ambiguous" if near else "none",
                      f"close to '{near}' but not equal; not merged" if near else "no entity with this key")
        if record:
            self.trace.append(m)
        return m

    def _near(self, key: str) -> str | None:
        """A candidate worth showing a reviewer: same numerals and most words shared."""
        a = set(key.split())
        for other, names in self._by_key.items():
            b = set(other.split())
            same_numbers = {t for t in a if t.isdigit()} == {t for t in b if t.isdigit()}
            if same_numbers and len(a & b) / max(len(a | b), 1) >= 0.6:
                return names[0]
        return None
