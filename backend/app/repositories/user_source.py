"""User source subscriptions (``user_sources``).

Database operations only: select, add, delete and flush. Never commits or rolls
back. Every query is scoped to one user id, which callers take from the
authenticated user.
"""

from datetime import datetime

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, contains_eager

from app.models.source import Source
from app.models.user_source import UserSource


def count_for_user(db: Session, *, user_id: int) -> int:
    """Number of sources the user follows (active or not)."""
    return db.scalar(
        select(func.count())
        .select_from(UserSource)
        .where(UserSource.user_id == user_id)
    )


def list_for_user(
    db: Session, *, user_id: int, limit: int, offset: int
) -> list[tuple[Source, datetime]]:
    """One page of the user's followed sources with their ``followed_at``.

    Inactive sources are included. Ordered by ``followed_at DESC`` then the
    subscription id DESC (stable when follows share a timestamp). Source and
    category come from the same JOINed query, so a page costs one query.
    """
    statement = (
        select(Source, UserSource.followed_at)
        .join(UserSource, UserSource.source_id == Source.id)
        .join(Source.category)
        .options(contains_eager(Source.category))
        .where(UserSource.user_id == user_id)
        .order_by(UserSource.followed_at.desc(), UserSource.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return [(source, followed_at) for source, followed_at in db.execute(statement)]


def add(db: Session, *, user_id: int, source_id: int) -> UserSource:
    """Insert a subscription and flush.

    The flush raises ``IntegrityError`` if the user already follows the source
    (``uq_user_sources_user_id_source_id``); the caller ends the transaction.
    """
    subscription = UserSource(user_id=user_id, source_id=source_id)
    db.add(subscription)
    db.flush()
    return subscription


def delete_for_user(db: Session, *, user_id: int, source_id: int) -> bool:
    """Delete only this user's subscription to the source; True if one existed.

    The source row itself is never touched.
    """
    result = db.execute(
        delete(UserSource).where(
            UserSource.user_id == user_id, UserSource.source_id == source_id
        )
    )
    return result.rowcount > 0
