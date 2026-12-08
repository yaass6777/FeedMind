"""Following and unfollowing catalog sources.

``follow_source`` and ``unfollow_source`` write, so they own their transaction:
they commit on success and roll back before any failure propagates.
``list_followed`` is read-only and never commits or rolls back.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.errors import is_unique_violation
from app.models.source import Source
from app.repositories import source as source_repository
from app.repositories import user_source as user_source_repository
from app.services.pagination import ResultPage
from app.services.source import SourceNotFoundError

_FOLLOW_CONSTRAINT = "uq_user_sources_user_id_source_id"


class AlreadyFollowingError(Exception):
    """The user already follows this source."""


class NotFollowingError(Exception):
    """The user does not follow this source."""


@dataclass(frozen=True, slots=True)
class FollowResult:
    source: Source
    followed_at: datetime


def list_followed(
    db: Session, *, user_id: int, limit: int, offset: int
) -> ResultPage[tuple[Source, datetime]]:
    """One page of ``(source, followed_at)``, inactive sources included. Read-only."""
    return ResultPage(
        items=user_source_repository.list_for_user(
            db, user_id=user_id, limit=limit, offset=offset
        ),
        total=user_source_repository.count_for_user(db, user_id=user_id),
    )


def follow_source(db: Session, *, user_id: int, source_id: int) -> FollowResult:
    """Follow an active catalog source and commit.

    Raises:
        SourceNotFoundError: the source does not exist or is inactive.
        AlreadyFollowingError: the user already follows it, found up front or
            reported by the unique constraint when a concurrent request wins.
    """
    try:
        found = source_repository.get_active(db, source_id=source_id, user_id=user_id)
        if found is None:
            raise SourceNotFoundError
        source, already_following = found
        if already_following:
            raise AlreadyFollowingError

        subscription = user_source_repository.add(
            db, user_id=user_id, source_id=source_id
        )
        db.commit()
    except IntegrityError as error:
        db.rollback()
        if is_unique_violation(error, _FOLLOW_CONSTRAINT):
            # The constraint is the final guard against concurrent duplicates.
            raise AlreadyFollowingError from None
        raise
    except Exception:
        # Includes the up-front SourceNotFoundError / AlreadyFollowingError.
        db.rollback()
        raise
    return FollowResult(source=source, followed_at=subscription.followed_at)


def unfollow_source(db: Session, *, user_id: int, source_id: int) -> None:
    """Remove the user's subscription (never the source) and commit.

    Raises:
        NotFollowingError: the user does not follow this source.
    """
    try:
        if not user_source_repository.delete_for_user(
            db, user_id=user_id, source_id=source_id
        ):
            raise NotFollowingError
        db.commit()
    except Exception:
        db.rollback()
        raise
