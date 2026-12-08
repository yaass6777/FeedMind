"""Feedback on articles: LIKE, DISLIKE and DISMISS.

``set_feedback`` and ``remove_feedback`` write, so they own their transaction:
they commit on success and roll back before any failure propagates.
``list_feedback`` is read-only and never commits or rolls back. The ``user_id``
always comes from the authenticated user.

A user has at most one current feedback per article; a new one replaces it.
DISMISS hides the article from the user's feed (not from browsing); LIKE and
DISLIKE are only recorded and shown as state.
"""

from datetime import datetime

from sqlalchemy.orm import Session

from app.models.enums import FeedbackType
from app.repositories import article_read as article_read_repository
from app.repositories import feedback as feedback_repository
from app.repositories.article_read import ArticleRecord
from app.repositories.feedback import StoredFeedback
from app.services.article import ArticleNotFoundError
from app.services.pagination import ResultPage


class NoFeedbackError(Exception):
    """The user has given no feedback on this article."""


def set_feedback(
    db: Session, *, user_id: int, article_id: int, feedback_type: FeedbackType
) -> StoredFeedback:
    """Create or replace the user's feedback on the article, and commit.

    Raises:
        ArticleNotFoundError: no article has this id.
    """
    try:
        if article_read_repository.lock_article(db, article_id=article_id) is None:
            raise ArticleNotFoundError
        stored = feedback_repository.upsert(
            db, user_id=user_id, article_id=article_id, feedback_type=feedback_type
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return stored


def remove_feedback(db: Session, *, user_id: int, article_id: int) -> None:
    """Remove the user's feedback on the article and commit.

    Raises:
        ArticleNotFoundError: no article has this id.
        NoFeedbackError: the article exists but the user gave no feedback on it.
    """
    try:
        if not feedback_repository.delete_for_user(
            db, user_id=user_id, article_id=article_id
        ):
            if article_read_repository.lock_article(db, article_id=article_id) is None:
                raise ArticleNotFoundError
            raise NoFeedbackError
        db.commit()
    except Exception:
        db.rollback()
        raise


def list_feedback(
    db: Session, *, user_id: int, limit: int, offset: int
) -> ResultPage[tuple[ArticleRecord, datetime]]:
    """One page of ``(article, feedback updated_at)``, latest first. Read-only."""
    return ResultPage(
        items=article_read_repository.list_with_feedback(
            db, user_id=user_id, limit=limit, offset=offset
        ),
        total=feedback_repository.count_for_user(db, user_id=user_id),
    )
