"""Pick the passages of a long document worth showing a model: keyword rank and meaning rank, fused.

BM25 finds the exact words (a fund or asset name); embeddings find the same idea in other words.
Reciprocal rank fusion combines the two orderings without having to compare their scores. With no
OpenAI key the keyword ranking is used alone. Vectors are cached by content, so there is no index to
build or keep in step.

shortcut: brute-force cosine over one document's passages; move to a vector index only if a single
search has to cover tens of thousands of passages.
"""

from __future__ import annotations

import math
import re
from collections import Counter

from .llm import LLM

RRF_K = 60  # the constant from the original RRF paper; damps the weight of the very top ranks


def tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def bm25(passages: list[str], query: str, k1: float = 1.5, b: float = 0.75) -> list[float]:
    docs = [tokens(p) for p in passages]
    avg = sum(len(d) for d in docs) / max(len(docs), 1) or 1.0
    df = Counter(t for d in docs for t in set(d))
    scores, terms = [], set(tokens(query))
    for d in docs:
        tf = Counter(d)
        scores.append(sum(math.log(1 + (len(docs) - df[t] + 0.5) / (df[t] + 0.5)) * tf[t] * (k1 + 1) /
                          (tf[t] + k1 * (1 - b + b * len(d) / avg)) for t in terms if t in tf))
    return scores


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b)) / ((math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))) or 1.0)


def rank(passages: list[str], query: str, llm: LLM | None, k: int) -> tuple[list[int], str]:
    """Indices of the k best passages, in document order, and the method used."""
    if len(passages) <= k:
        return list(range(len(passages))), "all passages (document is short)"
    order = lambda scores: sorted(range(len(scores)), key=lambda i: (-scores[i], i))  # noqa: E731
    rankings, method = [order(bm25(passages, query))], "keyword (BM25)"
    vectors = llm.embed([query] + passages) if llm else None
    if vectors:
        rankings.append(order([_cosine(vectors[0], v) for v in vectors[1:]]))
        method = "hybrid (BM25 + embeddings, reciprocal rank fusion)"
    places = [{i: n for n, i in enumerate(r, start=1)} for r in rankings]
    fused = [sum(1 / (RRF_K + place[i]) for place in places) for i in range(len(passages))]
    return sorted(order(fused)[:k]), method
