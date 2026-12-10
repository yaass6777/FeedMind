"""Per-user open and read state (``reading_history``).

Database operations only: atomic upserts, an update, a count and a listing of
opens. Never commits or rolls back. Every statement is scoped to one user id, which callers take from
the authenticated user. Listing opened articles lives in
:func:`app.repositories.article_read.list_opened`.

Opening and marking read are separate (master spec, table 10): opening only sets
the open timestamps, marking read/unread only sets ``is_read``/``read_at``. A row
created by marking read has no open timestamps and is not part of the history.
The schema has no open counter, so only the first and latest opens are kept.

The writes are single ``INSERT ... ON CONFLICT DO UPDATE`` statements on
``uq_reading_history_user_id_article_id``: concurrent requests for the same user
and article never create a second row or fail on the unique constraint, and each
update is computed from the row's current values, so none is lost.
"""

from datetime import datetime
from typing import Final

from sqlalchemy import func, select, true, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models.reading_history import ReadingHistory

READING_HISTORY_UNIQUE_CONSTRAINT: Final = "uq_reading_history_user_id_article_id"


def record_open(
    db: Session, *, user_id: int, article_id: int
) -> tuple[datetime, datetime]:
    """Record an open now; returns ``(first_opened_at, last_opened_at)``.

    The first open sets both timestamps. Later opens keep ``first_opened_at`` and
    move ``last_opened_at`` forward (``GREATEST`` never moves it back, which keeps
    ``last_opened_not_before_first`` satisfied). A row that only had read state
    gets its first open. ``is_read`` and ``read_at`` are never touched.
    """
    opened = insert(ReadingHistory).values(
        user_id=user_id,
        article_id=article_id,
        first_opened_at=func.now(),
        last_opened_at=func.now(),
    )
    statement = opened.on_conflict_do_update(
        constraint=READING_HISTORY_UNIQUE_CONSTRAINT,
        set_={
            "first_opened_at": func.coalesce(
                ReadingHistory.first_opened_at, opened.excluded.first_opened_at
            ),
            # GREATEST ignores NULL, so a never-opened row gets the new time.
            "last_opened_at": func.greatest(
                ReadingHistory.last_opened_at, opened.excluded.last_opened_at
            ),
        },
    ).returning(ReadingHistory.first_opened_at, ReadingHistory.last_opened_at)
    first_opened_at, last_opened_at = db.execute(statement).one()
    return first_opened_at, last_opened_at


def mark_read(db: Session, *, user_id: int, article_id: int) -> None:
    """Mark the article read; idempotent (an existing ``read_at`` is kept).

    Creates a row without open timestamps if the user never opened the article,
    so marking read never adds the article to the reading history.
    """
    marked = insert(ReadingHistory).values(
        user_id=user_id, article_id=article_id, is_read=True, read_at=func.now()
    )
    db.execute(
        marked.on_conflict_do_update(
            constraint=READING_HISTORY_UNIQUE_CONSTRAINT,
            set_={
                "is_read": true(),
                "read_at": func.coalesce(
                    ReadingHistory.read_at, marked.excluded.read_at
                ),
            },
        )
    )


def mark_unread(db: Session, *, user_id: int, article_id: int) -> bool:
    """Mark the article unread; True if the user had a row for it.

    Only ``is_read`` and ``read_at`` change: open timestamps are kept. No row is
    created when there is none (the article is already unread).
    """
    result = db.execute(
        update(ReadingHistory)
        .where(
            ReadingHistory.user_id == user_id,
            ReadingHistory.article_id == article_id,
        )
        .values(is_read=False, read_at=None)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount > 0


def count_opened_for_user(db: Session, *, user_id: int) -> int:
    """Number of articles the user has opened (the reading history's size)."""
    return db.scalar(
        select(func.count())
        .select_from(ReadingHistory)
        .where(
            ReadingHistory.user_id == user_id,
            ReadingHistory.first_opened_at.is_not(None),
        )
    )


def list_opens_for_user(db: Session, *, user_id: int) -> list[tuple[int, datetime]]:
    """``(article_id, last_opened_at)`` for every article the user has opened.

    One row per article (the table holds one per user and article), ordered by
    article id. Rows created only by marking an article read are left out.
    """
    return [
        (article_id, last_opened_at)
        for article_id, last_opened_at in db.execute(
            select(ReadingHistory.article_id, ReadingHistory.last_opened_at)
            .where(
                ReadingHistory.user_id == user_id,
                ReadingHistory.first_opened_at.is_not(None),
            )
            .order_by(ReadingHistory.article_id)
        )
    ]
