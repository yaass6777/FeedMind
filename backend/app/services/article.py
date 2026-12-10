"""Article browsing, article details and the feed (chronological and recommended).

Read-only: these functions never commit, roll back or modify anything, so there
is no transaction to own; ``get_db`` closes the session after the request. The
``user_id`` always comes from the authenticated user.
"""

from datetime import datetime

from sqlalchemy.orm import Session

from app.recommendation.index_cache import TfidfIndexCache
from app.repositories import article_read as article_read_repository
from app.repositories.article_read import ArticleRecord
from app.services import recommendation as recommendation_service
from app.services.pagination import ResultPage


class ArticleNotFoundError(Exception):
    """No article has the requested id."""


def browse_articles(
    db: Session,
    *,
    user_id: int,
    category_id: int | None,
    source_id: int | None,
    limit: int,
    offset: int,
) -> ResultPage[ArticleRecord]:
    """One page of every stored article, newest first, optionally filtered."""
    conditions = article_read_repository.browse_conditions(
        category_id=category_id, source_id=source_id
    )
    return _page(db, user_id=user_id, conditions=conditions, limit=limit, offset=offset)


def get_article(db: Session, *, user_id: int, article_id: int) -> ArticleRecord:
    """One article with the user's state.

    Raises:
        ArticleNotFoundError: no article has this id.
    """
    record = article_read_repository.get_article(
        db, user_id=user_id, article_id=article_id
    )
    if record is None:
        raise ArticleNotFoundError
    return record


def get_feed(
    db: Session,
    *,
    user_id: int,
    category_id: int | None,
    source_id: int | None,
    is_read: bool | None,
    limit: int,
    offset: int,
) -> ResultPage[ArticleRecord]:
    """One page of the user's chronological feed (``sort=latest``).

    Articles from the sources the user follows (including sources deactivated
    since), each once, newest first; articles the user dismissed are left out.
    LIKE and DISLIKE only show as feedback state.
    """
    conditions = article_read_repository.feed_conditions(
        user_id=user_id, category_id=category_id, source_id=source_id, is_read=is_read
    )
    return _page(db, user_id=user_id, conditions=conditions, limit=limit, offset=offset)


def get_recommended_feed(
    db: Session,
    *,
    user_id: int,
    index_cache: TfidfIndexCache,
    category_id: int | None,
    source_id: int | None,
    is_read: bool | None,
    limit: int,
    offset: int,
    now: datetime | None = None,
) -> ResultPage[ArticleRecord]:
    """One page of the user's recommended feed (``sort=recommended``).

    Every eligible article is ranked first (master spec 11.2: pagination comes
    last), then the page is cut from the ranking, so later pages hold exactly
    the articles ranked after earlier ones. Eligibility and filters are the
    chronological feed's, except that disliked articles are also excluded
    (spec 11.3); opened articles stay but rank after unopened ones. ``total``
    counts the ranked articles. The TF-IDF index comes from ``index_cache``,
    which builds it from this session when it is missing or expired.
    """
    index = index_cache.get(lambda: recommendation_service.load_index(db))
    ranking = recommendation_service.rank_for_user(
        db,
        user_id=user_id,
        index=index,
        now=now,
        category_id=category_id,
        source_id=source_id,
        is_read=is_read,
    )
    page_ids = [
        ranked.article_id for ranked in ranking.articles[offset : offset + limit]
    ]
    items = article_read_repository.list_articles_by_ids(
        db, user_id=user_id, article_ids=page_ids
    )
    return ResultPage(items=items, total=len(ranking.articles))


def _page(
    db: Session, *, user_id: int, conditions: list, limit: int, offset: int
) -> ResultPage[ArticleRecord]:
    total = article_read_repository.count_articles(db, conditions=conditions)
    items = article_read_repository.list_articles(
        db, user_id=user_id, conditions=conditions, limit=limit, offset=offset
    )
    return ResultPage(items=items, total=total)
