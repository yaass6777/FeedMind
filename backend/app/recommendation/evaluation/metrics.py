"""Offline recommendation metrics (master spec 11.11), standard definitions.

Each ranking metric looks at the top ``k`` items of one ranked list of article
ids. Relevance is binary: an article is relevant to the user or it is not.

- ``precision@k = |relevant in top k| / k``. A list shorter than ``k`` counts its
  missing positions as not relevant (the usual ``trec_eval`` convention).
- ``recall@k = |relevant in top k| / |relevant|``. Undefined without relevant
  items.
- ``NDCG@k = DCG@k / IDCG@k``, where ``DCG@k`` sums ``rel_i / log2(i + 1)`` over
  positions ``i = 1..k`` and ``IDCG@k`` is the DCG of an ideal list (every
  relevant item first). Undefined without relevant items.
- ``diversity@k``: intra-list diversity, the mean distance over all pairs of the
  top ``k`` items. The distance between two articles is the Jaccard distance of
  their category sets, ``1 - |A & B| / |A | B|``: 0 for the same categories, 1
  for none in common. Two uncategorized articles are at distance 0. A list with
  fewer than two items has diversity 0.
- ``catalog coverage@k``: the share of the catalog that appears in at least one
  user's top ``k``.

A ranking must list each item once; ``k`` must be at least 1.
"""

import math
from collections.abc import Collection, Iterable, Mapping, Sequence
from itertools import combinations


def _top(ranked: Sequence[int], k: int) -> Sequence[int]:
    if k < 1:
        raise ValueError("k must be at least 1")
    if len(set(ranked)) != len(ranked):
        raise ValueError("a ranking must list each item once")
    return ranked[:k]


def _hits(top: Sequence[int], relevant: Collection[int]) -> list[bool]:
    relevant = set(relevant)
    return [item in relevant for item in top]


def _require_relevant(relevant: Collection[int], metric: str) -> None:
    if not relevant:
        raise ValueError(f"{metric} is undefined without relevant items")


def precision_at_k(ranked: Sequence[int], relevant: Collection[int], k: int) -> float:
    """The share of the top ``k`` positions that hold a relevant item."""
    return sum(_hits(_top(ranked, k), relevant)) / k


def recall_at_k(ranked: Sequence[int], relevant: Collection[int], k: int) -> float:
    """The share of the relevant items that appear in the top ``k``."""
    top = _top(ranked, k)
    _require_relevant(relevant, "recall")
    return sum(_hits(top, relevant)) / len(set(relevant))


def ndcg_at_k(ranked: Sequence[int], relevant: Collection[int], k: int) -> float:
    """Normalized discounted cumulative gain of the top ``k`` (binary relevance)."""
    top = _top(ranked, k)
    _require_relevant(relevant, "NDCG")
    dcg = sum(
        1.0 / math.log2(position + 1)
        for position, hit in enumerate(_hits(top, relevant), start=1)
        if hit
    )
    ideal_hits = min(k, len(set(relevant)))
    idcg = sum(1.0 / math.log2(position + 1) for position in range(1, ideal_hits + 1))
    return dcg / idcg


def category_distance(first: Collection[int], second: Collection[int]) -> float:
    """Jaccard distance of two category sets (0 when both are empty)."""
    first, second = set(first), set(second)
    union = first | second
    if not union:
        return 0.0
    return 1.0 - len(first & second) / len(union)


def diversity_at_k(
    ranked: Sequence[int], categories: Mapping[int, Collection[int]], k: int
) -> float:
    """Mean pairwise category distance of the top ``k`` (0 for under two items).

    ``categories`` maps an article id to its category ids; an article missing
    from it has no category.
    """
    pairs = list(combinations(_top(ranked, k), 2))
    if not pairs:
        return 0.0
    return sum(
        category_distance(categories.get(a, ()), categories.get(b, ()))
        for a, b in pairs
    ) / len(pairs)


def catalog_coverage_at_k(
    rankings: Iterable[Sequence[int]], catalog: Collection[int], k: int
) -> float:
    """The share of ``catalog`` that appears in at least one top ``k``.

    Every recommended item must belong to the catalog.
    """
    catalog = set(catalog)
    if not catalog:
        raise ValueError("catalog coverage is undefined for an empty catalog")
    recommended: set[int] = set()
    for ranked in rankings:
        recommended |= set(_top(ranked, k))
    outside = recommended - catalog
    if outside:
        raise ValueError(f"recommended items outside the catalog: {sorted(outside)}")
    return len(recommended) / len(catalog)
