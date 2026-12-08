"""User category preferences (``user_preferences``).

Database operations only: select, lock, insert, delete. Never commits or rolls
back. Every query is scoped to one user id, which callers take from the
authenticated user. Preferences are binary selections: a row exists or it does
not (no weights).
"""

from collections.abc import Collection
from typing import Final

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models.category import Category
from app.models.user import User
from app.models.user_preference import UserPreference

PREFERENCE_UNIQUE_CONSTRAINT: Final = "uq_user_preferences_user_id_category_id"


def list_categories_for_user(db: Session, *, user_id: int) -> list[Category]:
    """The categories the user has selected, ordered by category id."""
    return list(
        db.scalars(
            select(Category)
            .join(UserPreference, UserPreference.category_id == Category.id)
            .where(UserPreference.user_id == user_id)
            .order_by(Category.id)
        )
    )


def lock_owner(db: Session, *, user_id: int) -> bool:
    """Lock the user's row until the transaction ends; True if the user exists.

    Serialises preference replacements for one user, so two concurrent
    replacements cannot interleave into a mixture of both selections.
    ``FOR NO KEY UPDATE`` does not block other transactions that only reference
    the user through a foreign key (follows, bookmarks, ...).
    """
    locked = db.scalar(
        select(User.id).where(User.id == user_id).with_for_update(key_share=True)
    )
    return locked is not None


def replace_for_user(
    db: Session, *, user_id: int, category_ids: Collection[int]
) -> None:
    """Make the user's selection exactly ``category_ids``.

    Rows for categories no longer selected are deleted; rows already present are
    kept (with their original ``created_at``); missing rows are inserted. An
    insert that meets an existing row is skipped (``ON CONFLICT DO NOTHING``)
    rather than failing.
    """
    wanted = set(category_ids)
    removal = delete(UserPreference).where(UserPreference.user_id == user_id)
    if wanted:
        removal = removal.where(UserPreference.category_id.not_in(wanted))
    db.execute(removal)
    if wanted:
        db.execute(
            insert(UserPreference)
            .values(
                [
                    {"user_id": user_id, "category_id": category_id}
                    for category_id in sorted(wanted)
                ]
            )
            .on_conflict_do_nothing(constraint=PREFERENCE_UNIQUE_CONSTRAINT)
        )
