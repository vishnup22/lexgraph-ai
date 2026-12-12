"""Reciprocal rank fusion (Cormack, Clarke & Buettcher, SIGIR 2009).

score(d) = sum over rankings r containing d of w_m / (k + rank_r(d)), with k = 60 and every
method weight w_m = 1 by default. Ties are broken by paragraph id so fusion is fully
deterministic.
"""

from collections.abc import Mapping, Sequence

from lexgraph.retrieval.types import Hit, RetrievalMethod


def reciprocal_rank_fusion(
    rankings: Sequence[Sequence[Hit]],
    k: int = 60,
    weights: Mapping[RetrievalMethod, float] | None = None,
) -> list[tuple[str, float, dict[RetrievalMethod, int]]]:
    if k < 1:
        raise ValueError("k must be positive")
    weight = dict(weights or {})
    if any(w < 0 for w in weight.values()):
        raise ValueError("method weights must not be negative")
    scores: dict[str, float] = {}
    ranks: dict[str, dict[RetrievalMethod, int]] = {}
    for ranking in rankings:
        for hit in ranking:
            share = weight.get(hit.method, 1.0) / (k + hit.rank)
            scores[hit.paragraph_id] = scores.get(hit.paragraph_id, 0.0) + share
            best = ranks.setdefault(hit.paragraph_id, {})
            best[hit.method] = min(best.get(hit.method, hit.rank), hit.rank)
    ordered = sorted(scores, key=lambda pid: (-scores[pid], pid))
    return [(pid, scores[pid], ranks[pid]) for pid in ordered]
