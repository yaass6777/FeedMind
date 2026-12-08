"""Article browsing, article details and the chronological feed.

Read-only: these functions never commit, roll back or modify anything, so there
is no transaction to own; ``get_db`` closes the session after the request. The
``user_id`` always comes from the authenticated user.
"""

from sqlalchemy.orm import Session

from app.repositories import article_read as article_read_repository
from app.repositories.article_read import ArticleRecord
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


def _page(
    db: Session, *, user_id: int, conditions: list, limit: int, offset: int
) -> ResultPage[ArticleRecord]:
    total = article_read_repository.count_articles(db, conditions=conditions)
    items = article_read_repository.list_articles(
        db, user_id=user_id, conditions=conditions, limit=limit, offset=offset
    )
    return ResultPage(items=items, total=total)
