"""The authenticated user's chronological feed: ``/feed``."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user
from app.core.errors import ApiError
from app.db.session import get_db
from app.models.user import User
from app.schemas.article import ArticlePublic, FeedQueryParams, FeedSort
from app.schemas.pagination import Page
from app.schemas.response import DataResponse, error_responses
from app.services import article as article_service

router = APIRouter(prefix="/feed", tags=["feed"])


@router.get(
    "",
    response_model=DataResponse[Page[ArticlePublic]],
    responses=error_responses(401, 422),
)
def get_feed(
    params: Annotated[FeedQueryParams, Query()],
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> DataResponse[Page[ArticlePublic]]:
    """Articles from the sources you follow, newest first, each once.

    Articles you dismissed are left out. ``is_read`` keeps only read or only
    unread articles. Only ``sort=latest`` (the default) is available until the
    recommendation engine exists; ``sort=recommended`` is rejected with 422.
    """
    if params.sort is not FeedSort.LATEST:
        raise ApiError(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "SORT_NOT_AVAILABLE",
            "Recommended sorting is not available yet; use sort=latest.",
        )
    result = article_service.get_feed(
        db,
        user_id=user.id,
        category_id=params.category_id,
        source_id=params.source_id,
        is_read=params.is_read,
        limit=params.limit,
        offset=params.offset,
    )
    items = [ArticlePublic.from_record(record) for record in result.items]
    return DataResponse(data=Page.of(items, total=result.total, params=params))
