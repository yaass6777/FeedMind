"""Category catalog queries. Database operations only: never commits or rolls back."""

from collections.abc import Collection

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.category import Category


def list_all(db: Session) -> list[Category]:
    """Every category, ordered by id (the seeded catalog order)."""
    return list(db.scalars(select(Category).order_by(Category.id)))


def get_by_ids(db: Session, *, category_ids: Collection[int]) -> list[Category]:
    """The categories among ``category_ids`` that exist, ordered by id.

    Unknown ids are simply absent from the result. No query for an empty input.
    """
    if not category_ids:
        return []
    return list(
        db.scalars(
            select(Category)
            .where(Category.id.in_(set(category_ids)))
            .order_by(Category.id)
        )
    )
