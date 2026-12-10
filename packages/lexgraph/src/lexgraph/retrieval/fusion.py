"""Reciprocal rank fusion (Cormack, Clarke & Buettcher, SIGIR 2009).

score(d) = sum over rankings r containing d of 1 / (k + rank_r(d)), with k = 60 by default.
Ties are broken by paragraph id so fusion is fully deterministic.
"""

from collections.abc import Sequence

from lexgraph.retrieval.types import Hit, RetrievalMethod


def reciprocal_rank_fusion(
    rankings: Sequence[Sequence[Hit]], k: int = 60
) -> list[tuple[str, float, dict[RetrievalMethod, int]]]:
    if k < 1:
        raise ValueError("k must be positive")
    scores: dict[str, float] = {}
    ranks: dict[str, dict[RetrievalMethod, int]] = {}
    for ranking in rankings:
        for hit in ranking:
            scores[hit.paragraph_id] = scores.get(hit.paragraph_id, 0.0) + 1.0 / (k + hit.rank)
            best = ranks.setdefault(hit.paragraph_id, {})
            best[hit.method] = min(best.get(hit.method, hit.rank), hit.rank)
    ordered = sorted(scores, key=lambda pid: (-scores[pid], pid))
    return [(pid, scores[pid], ranks[pid]) for pid in ordered]
