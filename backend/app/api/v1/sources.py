from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, status
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user
from app.core.errors import ApiError
from app.db.base import BIGINT_MAX
from app.db.session import get_db
from app.models.user import User
from app.schemas.pagination import Page, PaginationParams
from app.schemas.response import DataResponse, error_responses
from app.schemas.source import SourcePublic
from app.services import source as source_service

router = APIRouter(prefix="/sources", tags=["sources"])

SourceId = Annotated[int, Path(ge=1, le=BIGINT_MAX)]


def source_not_found() -> ApiError:
    """The 404 for an unknown or inactive source id, shared by source endpoints."""
    return ApiError(
        status.HTTP_404_NOT_FOUND,
        "SOURCE_NOT_FOUND",
        "The requested source does not exist.",
    )


@router.get(
    "",
    response_model=DataResponse[Page[SourcePublic]],
    responses=error_responses(401, 422),
)
def list_sources(
    page: Annotated[PaginationParams, Query()],
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> DataResponse[Page[SourcePublic]]:
    """Browse the curated catalog (active sources), ordered by name."""
    result = source_service.list_catalog(
        db, user_id=user.id, limit=page.limit, offset=page.offset
    )
    items = [
        SourcePublic.from_source(source, is_followed=followed)
        for source, followed in result.items
    ]
    return DataResponse(data=Page.of(items, total=result.total, params=page))


@router.get(
    "/{source_id}",
    response_model=DataResponse[SourcePublic],
    responses=error_responses(401, 404, 422),
)
def get_source(
    source_id: SourceId,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> DataResponse[SourcePublic]:
    """Details of one active catalog source."""
    try:
        source, followed = source_service.get_catalog_source(
            db, source_id=source_id, user_id=user.id
        )
    except source_service.SourceNotFoundError:
        raise source_not_found() from None
    return DataResponse(data=SourcePublic.from_source(source, is_followed=followed))
