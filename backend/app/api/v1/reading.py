"""Opening articles, read/unread state and the reading history.

``POST /articles/{article_id}/open``, ``PUT``/``DELETE /articles/{article_id}/read``
and ``GET /users/me/history``.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.v1.articles import ArticleId, article_not_found
from app.core.dependencies import get_current_user
from app.db.session import get_db
from app.models.user import User
from app.schemas.interaction import HistoryArticle, OpenedArticle
from app.schemas.pagination import Page, PaginationParams
from app.schemas.response import DataResponse, error_responses
from app.services import reading as reading_service
from app.services.article import ArticleNotFoundError

router = APIRouter(tags=["reading"])


@router.post(
    "/articles/{article_id}/open",
    response_model=DataResponse[OpenedArticle],
    responses=error_responses(401, 404, 422),
)
def open_article(
    article_id: ArticleId,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> DataResponse[OpenedArticle]:
    """Record that you opened the article and get the publisher's URL.

    The first open is kept; later opens move ``last_opened_at``. Opening does not
    mark the article read.
    """
    try:
        result = reading_service.record_open(db, user_id=user.id, article_id=article_id)
    except ArticleNotFoundError:
        raise article_not_found() from None
    return DataResponse(
        data=OpenedArticle(
            article_id=article_id,
            original_url=result.original_url,
            first_opened_at=result.first_opened_at,
            last_opened_at=result.last_opened_at,
        )
    )


@router.put(
    "/articles/{article_id}/read",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=error_responses(401, 404, 422),
)
def mark_read(
    article_id: ArticleId,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> None:
    """Mark the article read for you. Idempotent; does not record an open."""
    try:
        reading_service.mark_read(db, user_id=user.id, article_id=article_id)
    except ArticleNotFoundError:
        raise article_not_found() from None


@router.delete(
    "/articles/{article_id}/read",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=error_responses(401, 404, 422),
)
def mark_unread(
    article_id: ArticleId,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> None:
    """Mark the article unread for you. Idempotent; your opens are kept."""
    try:
        reading_service.mark_unread(db, user_id=user.id, article_id=article_id)
    except ArticleNotFoundError:
        raise article_not_found() from None


@router.get(
    "/users/me/history",
    response_model=DataResponse[Page[HistoryArticle]],
    responses=error_responses(401, 422),
)
def list_history(
    page: Annotated[PaginationParams, Query()],
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> DataResponse[Page[HistoryArticle]]:
    """Articles you have opened, most recently opened first.

    Articles only marked read, never opened, are not included.
    """
    result = reading_service.list_history(
        db, user_id=user.id, limit=page.limit, offset=page.offset
    )
    items = [
        HistoryArticle.from_history(
            record, first_opened_at=first_opened_at, last_opened_at=last_opened_at
        )
        for record, first_opened_at, last_opened_at in result.items
    ]
    return DataResponse(data=Page.of(items, total=result.total, params=page))
