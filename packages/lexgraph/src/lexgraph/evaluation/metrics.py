"""Evaluation metrics. Pure functions over explicit gold labels; nothing is estimated.

Retrieval metrics use graded relevance (``relevant`` maps id -> grade >= 1). Unjudged
results count as non-relevant, so reported scores are lower bounds for incompletely
judged pools; reports state the number of judged items per case.
"""

import math
from collections import Counter
from collections.abc import Mapping, Sequence


def recall_at_k(ranked: Sequence[str], relevant: Mapping[str, int], k: int) -> float:
    if not relevant:
        raise ValueError("recall is undefined without relevant items")
    return len(set(ranked[:k]) & relevant.keys()) / len(relevant)


def precision_at_k(ranked: Sequence[str], relevant: Mapping[str, int], k: int) -> float:
    if k < 1:
        raise ValueError("k must be positive")
    return sum(1 for item in ranked[:k] if item in relevant) / k


def reciprocal_rank(ranked: Sequence[str], relevant: Mapping[str, int]) -> float:
    for position, item in enumerate(ranked, start=1):
        if item in relevant:
            return 1.0 / position
    return 0.0


def ndcg_at_k(ranked: Sequence[str], relevant: Mapping[str, int], k: int) -> float:
    """nDCG with gain 2^grade - 1 and log2 discount (Jarvelin & Kekalainen, 2002)."""
    if not relevant:
        raise ValueError("nDCG is undefined without relevant items")

    def dcg(grades: Sequence[int]) -> float:
        return sum((2.0**g - 1) / math.log2(i + 2) for i, g in enumerate(grades))

    actual = dcg([relevant.get(item, 0) for item in ranked[:k]])
    ideal = dcg(sorted(relevant.values(), reverse=True)[:k])
    return actual / ideal


def precision_recall_f1(predicted: set[object], gold: set[object]) -> tuple[float, float, float]:
    """Exact-match P/R/F1. Empty prediction and empty gold scores 1.0 (nothing to find)."""
    if not predicted and not gold:
        return 1.0, 1.0, 1.0
    true_positive = len(predicted & gold)
    precision = true_positive / len(predicted) if predicted else 0.0
    recall = true_positive / len(gold) if gold else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return precision, recall, f1


def confusion(pairs: Sequence[tuple[str, str]]) -> dict[str, dict[str, int]]:
    """Confusion matrix from (gold, predicted) label pairs: matrix[gold][predicted]."""
    counts = Counter(pairs)
    labels = sorted({label for pair in pairs for label in pair})
    return {g: {p: counts[(g, p)] for p in labels} for g in labels}


def unsupported_acceptance_rate(pairs: Sequence[tuple[str, str]]) -> float | None:
    """Share of gold-unsupported/contradicted assertions the system labelled supported.

    This is the primary safety metric: it measures fabricated or wrong support passing
    verification. None when the benchmark has no negative cases (cannot be measured).
    """
    negatives = [p for g, p in pairs if g in ("unsupported", "contradicted")]
    if not negatives:
        return None
    return sum(1 for p in negatives if p == "supported") / len(negatives)


def mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None
