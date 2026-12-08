"""Article browsing and details: ``/articles``."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, status
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user
from app.core.errors import ApiError
from app.db.base import BIGINT_MAX
from app.db.session import get_db
from app.models.user import User
from app.schemas.article import ArticlePublic, ArticleQueryParams
from app.schemas.pagination import Page
from app.schemas.response import DataResponse, error_responses
from app.services import article as article_service

router = APIRouter(prefix="/articles", tags=["articles"])

ArticleId = Annotated[int, Path(ge=1, le=BIGINT_MAX)]


def article_not_found() -> ApiError:
    """The 404 for an unknown article id, shared by every article endpoint."""
    return ApiError(
        status.HTTP_404_NOT_FOUND,
        "ARTICLE_NOT_FOUND",
        "The requested article does not exist.",
    )


@router.get(
    "",
    response_model=DataResponse[Page[ArticlePublic]],
    responses=error_responses(401, 422),
)
def list_articles(
    params: Annotated[ArticleQueryParams, Query()],
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> DataResponse[Page[ArticlePublic]]:
    """Every stored article, newest first (undated last), optionally filtered."""
    result = article_service.browse_articles(
        db,
        user_id=user.id,
        category_id=params.category_id,
        source_id=params.source_id,
        limit=params.limit,
        offset=params.offset,
    )
    items = [ArticlePublic.from_record(record) for record in result.items]
    return DataResponse(data=Page.of(items, total=result.total, params=params))


@router.get(
    "/{article_id}",
    response_model=DataResponse[ArticlePublic],
    responses=error_responses(401, 404, 422),
)
def get_article(
    article_id: ArticleId,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> DataResponse[ArticlePublic]:
    """One article's metadata and the authenticated user's state for it."""
    try:
        record = article_service.get_article(db, user_id=user.id, article_id=article_id)
    except article_service.ArticleNotFoundError:
        raise article_not_found() from None
    return DataResponse(data=ArticlePublic.from_record(record))
