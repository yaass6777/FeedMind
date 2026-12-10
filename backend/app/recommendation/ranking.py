"""Hybrid ranking, recency and cold start (master spec 11.8 to 11.10).

Score (fixed global coefficients, never per user)::

    Score(u, a) = 0.50 C(u, a) + 0.20 P(u, a) + 0.20 I(u, a) + 0.10 R(a)

- ``C``: cosine similarity of the user's content profile and the article's
  TF-IDF vector (0..1).
- ``P``: 1 if the article has a category the user selected, else 0.
- ``I``: 1 if the article has one of the user's active inferred categories,
  else 0.
- ``R``: recency, ``exp(-lambda * age in days)`` with a 14-day half-life, so
  ``lambda = ln 2 / 14``.

A signal is *available* per user, not per article: ``C`` needs a content
profile, ``P`` at least one selected category, ``I`` at least one active
inferred category. Unavailable signals are left out and the remaining
coefficients are renormalized to sum to 1, so no made-up value stands in for a
missing signal. ``R`` is always available. Because availability is decided once
per user, every candidate is scored with the same coefficients and the scores
are comparable.

Per-article cases with a defined value:

- No ``published_at``: ``R = 0``, the limit of the decay for an infinitely old
  article. This matches the chronological feed, where undated articles sort last.
- ``published_at`` in the future: age 0, so ``R = 1``.
- An article missing from the TF-IDF index (ingested after the index was built)
  or with an all-zero vector: ``C = 0``. There is no textual evidence of
  similarity, as with any unrelated article.

Cold start (spec 11.10): with no selected category and no behavioral signal,
only ``R`` would be left, so the ranking falls back to plain chronological
order (newest first, undated last, then higher id first), the order of the
chronological feed. Selected categories alone already give a personalized
ranking.

Opened articles (FR-39, spec 11.3): every unopened candidate ranks before every
opened one, in both modes. Within each group the order is unchanged: score
(personalized mode only), then chronological. This is a grouping, not a
numerical penalty, so scores and coefficients are the same as without it. An
article counts as opened when the user's reading history has an open for it,
whatever feedback the user gave.

Disliked and dismissed articles are excluded. Candidates are expected to be the
articles of the user's followed sources; this module does not query anything.
"""

import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Final

from app.core.datetime_utils import require_aware
from app.recommendation.profile import UserProfile
from app.recommendation.vectors import TfidfIndex, cosine_similarities

CONTENT_WEIGHT: Final = 0.50
PREFERENCE_WEIGHT: Final = 0.20
INFERRED_WEIGHT: Final = 0.20
RECENCY_WEIGHT: Final = 0.10

RECENCY_HALF_LIFE_DAYS: Final = 14.0
RECENCY_DECAY_PER_DAY: Final = math.log(2) / RECENCY_HALF_LIFE_DAYS

_DAY: Final = timedelta(days=1)
_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_MICROSECOND: Final = timedelta(microseconds=1)


class RankingMode(StrEnum):
    PERSONALIZED = "personalized"  # at least one of C, P, I is available
    CHRONOLOGICAL = "chronological"  # cold-start fallback


@dataclass(frozen=True, slots=True)
class Candidate:
    """An article that may be recommended, with what scoring needs."""

    article_id: int
    published_at: datetime | None
    category_ids: frozenset[int] = frozenset()


@dataclass(frozen=True, slots=True)
class ScoreComponents:
    """The normalized components of one article's score; ``None`` = unavailable."""

    content: float | None
    preference: float | None
    inferred: float | None
    recency: float

    def __post_init__(self) -> None:
        for name in ("content", "preference", "inferred", "recency"):
            value = getattr(self, name)
            if value is not None and not 0.0 <= value <= 1.0:
                raise ValueError(f"{name} must be within 0..1, got {value}")


@dataclass(frozen=True, slots=True)
class RankedArticle:
    article_id: int
    score: float
    components: ScoreComponents


@dataclass(frozen=True, slots=True)
class Ranking:
    mode: RankingMode
    articles: tuple[RankedArticle, ...]


def recency_score(published_at: datetime | None, now: datetime) -> float:
    """``exp(-ln 2 / 14 * age in days)``: 1 when new, 0.5 at 14 days, toward 0.

    Missing dates score 0 and future dates score 1 (see the module docstring).
    """
    require_aware(now, "now")
    if published_at is None:
        return 0.0
    age_days = (now - require_aware(published_at, "published_at")) / _DAY
    return math.exp(-RECENCY_DECAY_PER_DAY * max(age_days, 0.0))


def hybrid_score(components: ScoreComponents) -> float:
    """The weighted mean of the available components, in 0..1.

    Unavailable components (``None``) are left out and the remaining
    coefficients renormalized; with everything available the coefficients
    already sum to 1.
    """
    weighted = [
        (CONTENT_WEIGHT, components.content),
        (PREFERENCE_WEIGHT, components.preference),
        (INFERRED_WEIGHT, components.inferred),
        (RECENCY_WEIGHT, components.recency),
    ]
    active = [(weight, value) for weight, value in weighted if value is not None]
    total_weight = sum(weight for weight, _ in active)
    return min(1.0, sum(weight * value for weight, value in active) / total_weight)


def _category_match(candidate: Candidate, categories: frozenset[int]) -> float | None:
    if not categories:
        return None  # the signal is unavailable for this user
    return 1.0 if candidate.category_ids & categories else 0.0


def _content_scores(
    profile: UserProfile, candidates: list[Candidate], index: TfidfIndex
) -> dict[int, float]:
    """``C`` for every candidate (0 outside the index); empty if no profile."""
    if profile.content_vector is None:
        return {}
    indexed = [c.article_id for c in candidates if c.article_id in index]
    scores = {c.article_id: 0.0 for c in candidates}
    if indexed:
        similarities = cosine_similarities(
            profile.content_vector, index.vectors(indexed)
        )[0]
        scores.update(zip(indexed, (float(s) for s in similarities), strict=True))
    return scores


def _chronological_key(candidate: Candidate) -> tuple[bool, int, int]:
    """Newest first, undated last, then higher id first (as the chronological feed)."""
    if candidate.published_at is None:
        return (True, 0, -candidate.article_id)
    microseconds = (candidate.published_at - _EPOCH) // _MICROSECOND
    return (False, -microseconds, -candidate.article_id)


def rank_candidates(
    profile: UserProfile,
    candidates: Iterable[Candidate],
    index: TfidfIndex,
    now: datetime,
) -> Ranking:
    """Score and order the candidates for the user, best first.

    Disliked and dismissed articles are dropped. Unopened articles come before
    opened ones; within each group equal scores fall back to the chronological
    order, so the result is fully deterministic. A candidate id given twice is
    an error (``ValueError``). ``profile`` must have been built with ``index``.
    """
    require_aware(now, "now")
    eligible: list[Candidate] = []
    seen: set[int] = set()
    for candidate in candidates:
        if candidate.article_id in seen:
            raise ValueError(f"duplicate candidate article id {candidate.article_id}")
        seen.add(candidate.article_id)
        if candidate.article_id not in profile.excluded_article_ids:
            eligible.append(candidate)

    content = _content_scores(profile, eligible, index)
    scored = []
    for candidate in eligible:
        components = ScoreComponents(
            content=content.get(candidate.article_id),
            preference=_category_match(candidate, profile.preferred_category_ids),
            inferred=_category_match(candidate, profile.inferred_category_ids),
            recency=recency_score(candidate.published_at, now),
        )
        ranked = RankedArticle(
            article_id=candidate.article_id,
            score=hybrid_score(components),
            components=components,
        )
        scored.append((candidate, ranked))

    personalized = bool(
        profile.content_vector is not None
        or profile.preferred_category_ids
        or profile.inferred_category_ids
    )
    opened = profile.opened_article_ids  # False (unopened) sorts first
    if personalized:
        scored.sort(
            key=lambda pair: (
                pair[0].article_id in opened,
                -pair[1].score,
                _chronological_key(pair[0]),
            )
        )
    else:
        scored.sort(
            key=lambda pair: (
                pair[0].article_id in opened,
                _chronological_key(pair[0]),
            )
        )
    return Ranking(
        mode=RankingMode.PERSONALIZED if personalized else RankingMode.CHRONOLOGICAL,
        articles=tuple(ranked for _, ranked in scored),
    )
