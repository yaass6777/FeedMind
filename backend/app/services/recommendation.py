"""Personalized ranking of a user's feed candidates (master spec 11.2 to 11.10).

Read-only: these functions never commit, roll back or write anything. The user's
signals and candidates are read through the repositories; the profile and the
ranking are computed by ``app.recommendation``. The ``user_id`` must come from
the authenticated user.

``load_index`` builds a TF-IDF index of every stored article; ranking takes the
index as a parameter. Caching and refreshing it (the in-memory TTL lifecycle,
``app.recommendation.index_cache``) belong to the feed, so it never happens
here. Every candidate is ranked; pagination is also left to the feed.
"""

from datetime import datetime

from sqlalchemy.orm import Session

from app.core.datetime_utils import utc_now
from app.recommendation.profile import ArticleOpen, UserSignals, build_profile
from app.recommendation.ranking import Candidate, Ranking, rank_candidates
from app.recommendation.vectors import ArticleDocument, TfidfIndex, build_tfidf_index
from app.repositories import article_read as article_read_repository
from app.repositories import feedback as feedback_repository
from app.repositories import reading_history as reading_history_repository
from app.repositories import user_preference as user_preference_repository


def load_signals(db: Session, *, user_id: int) -> UserSignals:
    """The user's preferences, feedback and opens (with the opened articles'
    categories), as the profile needs them."""
    opens = tuple(
        ArticleOpen(article_id=article_id, opened_at=opened_at)
        for article_id, opened_at in reading_history_repository.list_opens_for_user(
            db, user_id=user_id
        )
    )
    return UserSignals(
        preferred_category_ids=frozenset(
            category.id
            for category in user_preference_repository.list_categories_for_user(
                db, user_id=user_id
            )
        ),
        feedback=feedback_repository.list_types_for_user(db, user_id=user_id),
        opens=opens,
        article_categories=article_read_repository.category_ids_by_article(
            db, article_ids=[item.article_id for item in opens]
        ),
    )


def load_index(db: Session) -> TfidfIndex:
    """A TF-IDF index of every stored article's title and description."""
    return build_tfidf_index(
        ArticleDocument(id=article_id, title=title, description=description)
        for article_id, title, description in article_read_repository.list_article_texts(
            db
        )
    )


def load_candidates(
    db: Session,
    *,
    user_id: int,
    category_id: int | None = None,
    source_id: int | None = None,
    is_read: bool | None = None,
) -> list[Candidate]:
    """Articles from the user's followed sources (not dismissed), with categories.

    ``category_id``, ``source_id`` and ``is_read`` narrow them as they narrow
    the chronological feed.
    """
    rows = article_read_repository.list_candidates(
        db,
        user_id=user_id,
        category_id=category_id,
        source_id=source_id,
        is_read=is_read,
    )
    categories = article_read_repository.category_ids_by_article(
        db, article_ids=[article_id for article_id, _ in rows]
    )
    return [
        Candidate(
            article_id=article_id,
            published_at=published_at,
            category_ids=categories.get(article_id, frozenset()),
        )
        for article_id, published_at in rows
    ]


def rank_for_user(
    db: Session,
    *,
    user_id: int,
    index: TfidfIndex,
    now: datetime | None = None,
    category_id: int | None = None,
    source_id: int | None = None,
    is_read: bool | None = None,
) -> Ranking:
    """Every candidate article for the user, best first. Read-only.

    ``index`` is the current TF-IDF index of the articles; ``now`` defaults to
    the current UTC time and anchors recency and the inferred-interest window.
    The filters narrow the candidates only: the profile always comes from all of
    the user's signals. Every score depends on the user and the article alone,
    so a filtered ranking is the unfiltered ranking without the other articles.
    """
    now = utc_now() if now is None else now
    profile = build_profile(load_signals(db, user_id=user_id), index, now)
    candidates = load_candidates(
        db,
        user_id=user_id,
        category_id=category_id,
        source_id=source_id,
        is_read=is_read,
    )
    return rank_candidates(profile, candidates, index, now)
