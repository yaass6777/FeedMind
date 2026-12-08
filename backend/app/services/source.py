"""Source catalog business logic.

Both operations are read-only: they never commit, roll back or modify anything,
so (unlike the write services) there is no transaction to own here; ``get_db``
closes the session after the request.
"""

from sqlalchemy.orm import Session

from app.models.source import Source
from app.repositories import source as source_repository
from app.services.pagination import ResultPage


class SourceNotFoundError(Exception):
    """No active source has the requested id (missing and inactive look the same)."""


def list_catalog(
    db: Session, *, user_id: int, limit: int, offset: int
) -> ResultPage[tuple[Source, bool]]:
    """One page of the active catalog as ``(source, followed by the user)``."""
    return ResultPage(
        items=source_repository.list_active(
            db, user_id=user_id, limit=limit, offset=offset
        ),
        total=source_repository.count_active(db),
    )


def get_catalog_source(
    db: Session, *, source_id: int, user_id: int
) -> tuple[Source, bool]:
    """An active source and whether the current user follows it.

    Raises:
        SourceNotFoundError: the source does not exist or is inactive.
    """
    result = source_repository.get_active(db, source_id=source_id, user_id=user_id)
    if result is None:
        raise SourceNotFoundError
    return result
