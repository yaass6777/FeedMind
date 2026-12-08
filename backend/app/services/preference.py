"""The authenticated user's category preferences.

Preferences are binary category selections (no weights). ``get_preferences`` is
read-only and never commits or rolls back. ``replace_preferences`` writes, so it
owns its transaction: it commits on success and rolls back before any failure
propagates.
"""

from collections.abc import Iterable

from sqlalchemy.orm import Session

from app.models.category import Category
from app.repositories import category as category_repository
from app.repositories import user_preference as user_preference_repository


class UnknownCategoryError(Exception):
    """At least one requested category does not exist."""


def get_preferences(db: Session, *, user_id: int) -> list[Category]:
    """The user's selected categories, ordered by id. Read-only."""
    return user_preference_repository.list_categories_for_user(db, user_id=user_id)


def replace_preferences(
    db: Session, *, user_id: int, category_ids: Iterable[int]
) -> list[Category]:
    """Replace the user's whole selection with ``category_ids`` and commit.

    Duplicate ids count once; an empty selection clears every preference. All ids
    are validated before anything is changed, so an invalid request leaves the
    previous selection intact. Returns the stored selection, ordered by id.

    Raises:
        UnknownCategoryError: an id does not name an existing category.
    """
    wanted = sorted(set(category_ids))
    try:
        found = category_repository.get_by_ids(db, category_ids=wanted)
        if len(found) != len(wanted):
            raise UnknownCategoryError
        user_preference_repository.lock_owner(db, user_id=user_id)
        user_preference_repository.replace_for_user(
            db, user_id=user_id, category_ids=wanted
        )
        db.commit()
    except Exception:
        # Includes the up-front UnknownCategoryError: nothing has been written.
        db.rollback()
        raise
    # Read back what was committed (the commit expired the loaded objects).
    return get_preferences(db, user_id=user_id)
