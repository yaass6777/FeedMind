"""The authenticated user's source subscriptions: ``/users/me/sources``."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.v1.sources import SourceId, source_not_found
from app.core.dependencies import get_current_user
from app.core.errors import ApiError
from app.db.session import get_db
from app.models.user import User
from app.schemas.pagination import Page, PaginationParams
from app.schemas.response import DataResponse, error_responses
from app.schemas.source import FollowedSource
from app.services import subscription as subscription_service
from app.services.source import SourceNotFoundError

router = APIRouter(prefix="/users/me/sources", tags=["subscriptions"])


@router.get(
    "",
    response_model=DataResponse[Page[FollowedSource]],
    responses=error_responses(401, 422),
)
def list_followed_sources(
    page: Annotated[PaginationParams, Query()],
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> DataResponse[Page[FollowedSource]]:
    """Sources the authenticated user follows, most recently followed first."""
    result = subscription_service.list_followed(
        db, user_id=user.id, limit=page.limit, offset=page.offset
    )
    items = [
        FollowedSource.from_follow(source, followed_at=followed_at)
        for source, followed_at in result.items
    ]
    return DataResponse(data=Page.of(items, total=result.total, params=page))


@router.post(
    "/{source_id}",
    status_code=status.HTTP_201_CREATED,
    response_model=DataResponse[FollowedSource],
    responses=error_responses(401, 404, 409, 422),
)
def follow_source(
    source_id: SourceId,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> DataResponse[FollowedSource]:
    """Follow an active catalog source."""
    try:
        result = subscription_service.follow_source(
            db, user_id=user.id, source_id=source_id
        )
    except SourceNotFoundError:
        raise source_not_found() from None
    except subscription_service.AlreadyFollowingError:
        raise ApiError(
            status.HTTP_409_CONFLICT,
            "ALREADY_FOLLOWING",
            "You already follow this source.",
        ) from None
    return DataResponse(
        data=FollowedSource.from_follow(result.source, followed_at=result.followed_at)
    )


@router.delete(
    "/{source_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=error_responses(401, 404, 422),
)
def unfollow_source(
    source_id: SourceId,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> None:
    """Stop following a source. The source itself is never deleted."""
    try:
        subscription_service.unfollow_source(db, user_id=user.id, source_id=source_id)
    except subscription_service.NotFollowingError:
        raise ApiError(
            status.HTTP_404_NOT_FOUND,
            "NOT_FOLLOWING",
            "You do not follow this source.",
        ) from None
