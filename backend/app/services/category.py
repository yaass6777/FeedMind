"""Category catalog. Read-only: never commits or rolls back."""

from sqlalchemy.orm import Session

from app.models.category import Category
from app.repositories import category as category_repository


def list_categories(db: Session) -> list[Category]:
    """Every category, ordered by id."""
    return category_repository.list_all(db)
