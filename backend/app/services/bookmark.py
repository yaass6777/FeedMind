"""Bookmarking articles and listing the user's bookmarks.

``add_bookmark`` and ``remove_bookmark`` write, so they own their transaction:
they commit on success and roll back before any failure propagates.
``list_bookmarks`` is read-only and never commits or rolls back. The ``user_id``
always comes from the authenticated user.
"""

from datetime import datetime

from sqlalchemy.orm import Session

from app.repositories import article_read as article_read_repository
from app.repositories import bookmark as bookmark_repository
from app.repositories.article_read import ArticleRecord
from app.services.article import ArticleNotFoundError
from app.services.pagination import ResultPage


class AlreadyBookmarkedError(Exception):
    """The user has already bookmarked this article."""


class NotBookmarkedError(Exception):
    """The user has not bookmarked this article."""


def add_bookmark(db: Session, *, user_id: int, article_id: int) -> datetime:
    """Bookmark the article and commit; returns ``bookmarked_at``.

    Raises:
        ArticleNotFoundError: no article has this id.
        AlreadyBookmarkedError: the user already bookmarked it (including when a
            concurrent request bookmarked it first).
    """
    try:
        if article_read_repository.lock_article(db, article_id=article_id) is None:
            raise ArticleNotFoundError
        bookmarked_at = bookmark_repository.add(
            db, user_id=user_id, article_id=article_id
        )
        if bookmarked_at is None:
            raise AlreadyBookmarkedError
        db.commit()
    except Exception:
        # Includes the up-front ArticleNotFoundError / AlreadyBookmarkedError.
        db.rollback()
        raise
    return bookmarked_at


def remove_bookmark(db: Session, *, user_id: int, article_id: int) -> None:
    """Remove the user's bookmark (never the article) and commit.

    Raises:
        ArticleNotFoundError: no article has this id.
        NotBookmarkedError: the article exists but the user has not bookmarked it.
    """
    try:
        if not bookmark_repository.delete_for_user(
            db, user_id=user_id, article_id=article_id
        ):
            # Only now find out which error applies (no extra query on success).
            if article_read_repository.lock_article(db, article_id=article_id) is None:
                raise ArticleNotFoundError
            raise NotBookmarkedError
        db.commit()
    except Exception:
        db.rollback()
        raise


def list_bookmarks(
    db: Session, *, user_id: int, limit: int, offset: int
) -> ResultPage[tuple[ArticleRecord, datetime]]:
    """One page of ``(article, bookmarked_at)``, newest bookmark first. Read-only."""
    return ResultPage(
        items=article_read_repository.list_bookmarked(
            db, user_id=user_id, limit=limit, offset=offset
        ),
        total=bookmark_repository.count_for_user(db, user_id=user_id),
    )
