"""User interest profiles (master spec 11.6 and 11.7).

A profile is derived from the user's existing records whenever it is needed;
nothing is stored. Each signal has one job:

- **Explicit category preferences** are positive category interest, immediately
  and without a threshold. They are binary (selected or not): there are no
  user-specific weights.
- **LIKE** is a positive content signal, immediately.
- **Opens** (reading history) are a positive content signal, and the only input
  to inferred category interests.
- **DISLIKE** is a negative content signal, and the article is excluded from
  the user's recommendations.
- **DISMISS** only excludes that article. It is not a negative signal: it says
  nothing about the article's content or category.

Inferred category interest (spec 11.7): a category is active when the user has
opened at least ``INFERRED_INTEREST_MIN_ARTICLES`` distinct articles in it whose
most recent open is within ``INFERRED_INTEREST_WINDOW`` of ``now``. An open
exactly at the window's start counts (``last_opened_at >= now - 30 days``, as in
the spec's SQL). The window is exactly 30 x 24 hours. Repeated opens of one
article count once, and an article counts once for each of its categories.

Content profile (the spec leaves the aggregation open; this is the simplest
choice without extra parameters)::

    profile = max(0, sum of v(a) for positive a - sum of v(a) for negative a)

``v(a)`` is the article's TF-IDF row from the Package 1 index, already
L2-normalized, so every article has the same influence whatever its length. An
article counts once: positive if the user liked or opened it, negative if the
user disliked it. Explicit feedback overrides an implicit open of the same
article, so an article that was opened and then disliked is only negative. Terms
weighted more heavily on the negative side are clipped to zero, which keeps the
profile non-negative so cosine similarity stays in 0..1. A like and an open have
the same influence; weighting them differently would need a coefficient that the
spec does not give.
"""

from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Final

import numpy as np
from scipy import sparse

from app.core.datetime_utils import require_aware
from app.models.enums import FeedbackType
from app.recommendation.vectors import TfidfIndex

INFERRED_INTEREST_MIN_ARTICLES: Final = 3
INFERRED_INTEREST_WINDOW: Final = timedelta(days=30)

# Profile weights at or below this are rounding residue from subtraction.
_ZERO_TOLERANCE: Final = 1e-12


@dataclass(frozen=True, slots=True)
class ArticleOpen:
    """An article the user opened, and when (``reading_history.last_opened_at``).

    ``opened_at`` must be timezone-aware (``ValueError`` otherwise), so opens in
    different time zones compare as instants and never fail mid-calculation.
    """

    article_id: int
    opened_at: datetime

    def __post_init__(self) -> None:
        require_aware(self.opened_at, "opened_at")


@dataclass(frozen=True, slots=True)
class UserSignals:
    """Everything a profile is built from, as read from the database.

    ``feedback`` maps article ids to the user's single current feedback on them.
    ``article_categories`` must hold the categories of every opened article (an
    article missing from it has no category).
    """

    preferred_category_ids: frozenset[int] = frozenset()
    feedback: Mapping[int, FeedbackType] = field(default_factory=dict)
    opens: tuple[ArticleOpen, ...] = ()
    article_categories: Mapping[int, frozenset[int]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class UserProfile:
    """A user's interests at one moment, ready for ranking.

    ``content_vector`` is a ``1 x len(index.vocabulary)`` CSR row in the TF-IDF
    space of the index the profile was built with, or ``None`` when there is no
    content signal (no liked or opened article with a usable vector, or the
    negative signals outweigh all of it). ``opened_article_ids`` are every
    article the user has opened, whatever its feedback; ranking places them
    after the unopened ones (FR-39).
    """

    preferred_category_ids: frozenset[int]
    inferred_category_ids: frozenset[int]
    content_vector: sparse.csr_matrix | None
    excluded_article_ids: frozenset[int]
    opened_article_ids: frozenset[int]


def latest_opens(opens: Iterable[ArticleOpen]) -> dict[int, datetime]:
    """Each opened article once, with its most recent open time."""
    latest: dict[int, datetime] = {}
    for item in opens:
        previous = latest.get(item.article_id)
        if previous is None or item.opened_at > previous:
            latest[item.article_id] = item.opened_at
    return latest


def inferred_category_ids(
    opens: Iterable[ArticleOpen],
    article_categories: Mapping[int, Collection[int]],
    now: datetime,
) -> frozenset[int]:
    """Categories with at least 3 distinct articles opened in the last 30 days.

    An article counts when its most recent open is at or after ``now - 30 days``.
    Each article counts once per category, however often it was opened. Opens
    after ``now`` (clock skew) are inside the window.
    """
    window_start = require_aware(now, "now") - INFERRED_INTEREST_WINDOW
    articles_per_category: Counter[int] = Counter()
    for article_id, opened_at in latest_opens(opens).items():
        if opened_at >= window_start:
            articles_per_category.update(set(article_categories.get(article_id, ())))
    return frozenset(
        category_id
        for category_id, articles in articles_per_category.items()
        if articles >= INFERRED_INTEREST_MIN_ARTICLES
    )


def _row_sum(rows: sparse.csr_matrix) -> sparse.csr_matrix:
    """The sum of the rows as a ``1 x n`` CSR row, without densifying."""
    return sparse.csr_matrix(np.ones((1, rows.shape[0]))) @ rows


def content_profile_vector(
    index: TfidfIndex,
    *,
    positive_ids: Collection[int],
    negative_ids: Collection[int] = (),
) -> sparse.csr_matrix | None:
    """The clipped sum of positive minus negative article vectors (see module doc).

    Articles missing from the index, and articles with zero vectors, contribute
    nothing. Returns ``None`` when no positive weight is left. Rows are summed in
    article-id order, so the result is the same whatever order the ids come in.
    An id in both collections is a caller error (``ValueError``).
    """
    positive, negative = set(positive_ids), set(negative_ids)
    if positive & negative:
        raise ValueError("an article cannot be both a positive and a negative signal")
    positive_rows = sorted(article_id for article_id in positive if article_id in index)
    if not positive_rows:
        return None

    profile = _row_sum(index.vectors(positive_rows))
    negative_rows = sorted(article_id for article_id in negative if article_id in index)
    if negative_rows:
        profile = sparse.csr_matrix(profile - _row_sum(index.vectors(negative_rows)))
    profile.data[profile.data <= _ZERO_TOLERANCE] = 0.0
    profile.eliminate_zeros()
    return profile if profile.nnz else None


def build_profile(
    signals: UserSignals, index: TfidfIndex, now: datetime
) -> UserProfile:
    """The user's profile from their signals (rules in the module docstring)."""
    liked = _with_feedback(signals.feedback, FeedbackType.LIKE)
    disliked = _with_feedback(signals.feedback, FeedbackType.DISLIKE)
    dismissed = _with_feedback(signals.feedback, FeedbackType.DISMISS)
    opened = {item.article_id for item in signals.opens}
    return UserProfile(
        preferred_category_ids=frozenset(signals.preferred_category_ids),
        inferred_category_ids=inferred_category_ids(
            signals.opens, signals.article_categories, now
        ),
        content_vector=content_profile_vector(
            index, positive_ids=(liked | opened) - disliked, negative_ids=disliked
        ),
        excluded_article_ids=frozenset(disliked | dismissed),
        opened_article_ids=frozenset(opened),
    )


def _with_feedback(
    feedback: Mapping[int, FeedbackType], kind: FeedbackType
) -> set[int]:
    return {article_id for article_id, given in feedback.items() if given is kind}
