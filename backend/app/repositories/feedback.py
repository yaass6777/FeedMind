"""User feedback on articles (``feedback``).

Database operations only: an atomic upsert, delete, count and a listing of the
feedback types. Never commits or rolls back. Every statement is scoped to one user id, which callers take from the
authenticated user. Listing articles with feedback lives in
:func:`app.repositories.article_read.list_with_feedback`.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Final

from sqlalchemy import case, delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models.enums import FeedbackType
from app.models.feedback import Feedback

FEEDBACK_UNIQUE_CONSTRAINT: Final = "uq_feedback_user_id_article_id"


@dataclass(frozen=True, slots=True)
class StoredFeedback:
    feedback_type: FeedbackType
    created_at: datetime
    updated_at: datetime


def upsert(
    db: Session, *, user_id: int, article_id: int, feedback_type: FeedbackType
) -> StoredFeedback:
    """Create or replace the user's single feedback row for the article.

    One ``INSERT ... ON CONFLICT DO UPDATE`` on ``uq_feedback_user_id_article_id``:
    concurrent requests never create a second row or fail on the constraint (the
    last one wins). Re-submitting the same type keeps ``updated_at``; a new type
    replaces it and sets ``updated_at`` to now. ``created_at`` is never changed.
    """
    given = insert(Feedback).values(
        user_id=user_id, article_id=article_id, feedback_type=feedback_type
    )
    statement = given.on_conflict_do_update(
        constraint=FEEDBACK_UNIQUE_CONSTRAINT,
        set_={
            "feedback_type": given.excluded.feedback_type,
            "updated_at": case(
                (
                    Feedback.feedback_type == given.excluded.feedback_type,
                    Feedback.updated_at,
                ),
                else_=func.now(),
            ),
        },
    ).returning(Feedback.feedback_type, Feedback.created_at, Feedback.updated_at)
    stored_type, created_at, updated_at = db.execute(statement).one()
    return StoredFeedback(
        feedback_type=FeedbackType(stored_type),
        created_at=created_at,
        updated_at=updated_at,
    )


def delete_for_user(db: Session, *, user_id: int, article_id: int) -> bool:
    """Delete only this user's feedback on the article; True if there was some."""
    result = db.execute(
        delete(Feedback).where(
            Feedback.user_id == user_id, Feedback.article_id == article_id
        )
    )
    return result.rowcount > 0


def count_for_user(db: Session, *, user_id: int) -> int:
    """Number of articles the user has given feedback on."""
    return db.scalar(
        select(func.count()).select_from(Feedback).where(Feedback.user_id == user_id)
    )


def list_types_for_user(db: Session, *, user_id: int) -> dict[int, FeedbackType]:
    """The user's current feedback type for each article they gave feedback on."""
    return {
        article_id: FeedbackType(feedback_type)
        for article_id, feedback_type in db.execute(
            select(Feedback.article_id, Feedback.feedback_type)
            .where(Feedback.user_id == user_id)
            .order_by(Feedback.article_id)
        )
    }
