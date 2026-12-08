"""User bookmarks (``bookmarks``).

Database operations only: insert, delete and count. Never commits or rolls back.
Every statement is scoped to one user id, which callers take from the
authenticated user. Listing bookmarked articles lives in
:func:`app.repositories.article_read.list_bookmarked`.
"""

from datetime import datetime
from typing import Final

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models.bookmark import Bookmark

BOOKMARK_UNIQUE_CONSTRAINT: Final = "uq_bookmarks_user_id_article_id"


def add(db: Session, *, user_id: int, article_id: int) -> datetime | None:
    """Bookmark the article; its ``created_at``, or None if already bookmarked.

    ``ON CONFLICT DO NOTHING`` makes the duplicate check atomic: of two concurrent
    requests one inserts and the other gets None, never a unique-violation error.
    """
    return db.scalar(
        insert(Bookmark)
        .values(user_id=user_id, article_id=article_id)
        .on_conflict_do_nothing(constraint=BOOKMARK_UNIQUE_CONSTRAINT)
        .returning(Bookmark.created_at)
    )


def delete_for_user(db: Session, *, user_id: int, article_id: int) -> bool:
    """Delete only this user's bookmark of the article; True if one existed."""
    result = db.execute(
        delete(Bookmark).where(
            Bookmark.user_id == user_id, Bookmark.article_id == article_id
        )
    )
    return result.rowcount > 0


def count_for_user(db: Session, *, user_id: int) -> int:
    """Number of articles the user has bookmarked."""
    return db.scalar(
        select(func.count()).select_from(Bookmark).where(Bookmark.user_id == user_id)
    )
