"""Opening articles, read/unread state and the reading history.

``record_open``, ``mark_read`` and ``mark_unread`` write, so they own their
transaction: they commit on success and roll back before any failure propagates.
``list_history`` is read-only and never commits or rolls back. The ``user_id``
always comes from the authenticated user.

Opening and marking read are separate actions (master spec, table 10): marking
read never adds the article to the history, and marking unread keeps the opens.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session

from app.repositories import article_read as article_read_repository
from app.repositories import reading_history as reading_history_repository
from app.repositories.article_read import ArticleRecord
from app.services.article import ArticleNotFoundError
from app.services.pagination import ResultPage


@dataclass(frozen=True, slots=True)
class OpenResult:
    original_url: str  # where the reader is sent
    first_opened_at: datetime
    last_opened_at: datetime


def record_open(db: Session, *, user_id: int, article_id: int) -> OpenResult:
    """Record that the user opened the article now, and commit.

    Raises:
        ArticleNotFoundError: no article has this id.
    """
    try:
        original_url = article_read_repository.lock_article(db, article_id=article_id)
        if original_url is None:
            raise ArticleNotFoundError
        first_opened_at, last_opened_at = reading_history_repository.record_open(
            db, user_id=user_id, article_id=article_id
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return OpenResult(
        original_url=original_url,
        first_opened_at=first_opened_at,
        last_opened_at=last_opened_at,
    )


def mark_read(db: Session, *, user_id: int, article_id: int) -> None:
    """Mark the article read for the user (idempotent) and commit.

    Raises:
        ArticleNotFoundError: no article has this id.
    """
    try:
        if article_read_repository.lock_article(db, article_id=article_id) is None:
            raise ArticleNotFoundError
        reading_history_repository.mark_read(db, user_id=user_id, article_id=article_id)
        db.commit()
    except Exception:
        db.rollback()
        raise


def mark_unread(db: Session, *, user_id: int, article_id: int) -> None:
    """Mark the article unread for the user (idempotent) and commit.

    Raises:
        ArticleNotFoundError: no article has this id.
    """
    try:
        had_row = reading_history_repository.mark_unread(
            db, user_id=user_id, article_id=article_id
        )
        # No row: already unread, unless the article does not exist.
        if (
            not had_row
            and article_read_repository.lock_article(db, article_id=article_id) is None
        ):
            raise ArticleNotFoundError
        db.commit()
    except Exception:
        db.rollback()
        raise


def list_history(
    db: Session, *, user_id: int, limit: int, offset: int
) -> ResultPage[tuple[ArticleRecord, datetime, datetime]]:
    """One page of the articles the user opened, most recent open first. Read-only.

    Items are ``(article, first_opened_at, last_opened_at)``.
    """
    return ResultPage(
        items=article_read_repository.list_opened(
            db, user_id=user_id, limit=limit, offset=offset
        ),
        total=reading_history_repository.count_opened_for_user(db, user_id=user_id),
    )
