"""The authenticated user's bookmarks.

``POST``/``DELETE /articles/{article_id}/bookmark`` and ``GET /users/me/bookmarks``.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.v1.articles import ArticleId, article_not_found
from app.core.dependencies import get_current_user
from app.core.errors import ApiError
from app.db.session import get_db
from app.models.user import User
from app.schemas.interaction import BookmarkedArticle, BookmarkPublic
from app.schemas.pagination import Page, PaginationParams
from app.schemas.response import DataResponse, error_responses
from app.services import bookmark as bookmark_service
from app.services.article import ArticleNotFoundError

router = APIRouter(tags=["bookmarks"])


@router.post(
    "/articles/{article_id}/bookmark",
    status_code=status.HTTP_201_CREATED,
    response_model=DataResponse[BookmarkPublic],
    responses=error_responses(401, 404, 409, 422),
)
def add_bookmark(
    article_id: ArticleId,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> DataResponse[BookmarkPublic]:
    """Bookmark an article."""
    try:
        bookmarked_at = bookmark_service.add_bookmark(
            db, user_id=user.id, article_id=article_id
        )
    except ArticleNotFoundError:
        raise article_not_found() from None
    except bookmark_service.AlreadyBookmarkedError:
        raise ApiError(
            status.HTTP_409_CONFLICT,
            "ALREADY_BOOKMARKED",
            "You have already bookmarked this article.",
        ) from None
    return DataResponse(
        data=BookmarkPublic(article_id=article_id, bookmarked_at=bookmarked_at)
    )


@router.delete(
    "/articles/{article_id}/bookmark",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=error_responses(401, 404, 422),
)
def remove_bookmark(
    article_id: ArticleId,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> None:
    """Remove your bookmark. The article itself is never deleted."""
    try:
        bookmark_service.remove_bookmark(db, user_id=user.id, article_id=article_id)
    except ArticleNotFoundError:
        raise article_not_found() from None
    except bookmark_service.NotBookmarkedError:
        raise ApiError(
            status.HTTP_404_NOT_FOUND,
            "NOT_BOOKMARKED",
            "You have not bookmarked this article.",
        ) from None


@router.get(
    "/users/me/bookmarks",
    response_model=DataResponse[Page[BookmarkedArticle]],
    responses=error_responses(401, 422),
)
def list_bookmarks(
    page: Annotated[PaginationParams, Query()],
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> DataResponse[Page[BookmarkedArticle]]:
    """Your bookmarked articles, most recently bookmarked first."""
    result = bookmark_service.list_bookmarks(
        db, user_id=user.id, limit=page.limit, offset=page.offset
    )
    items = [
        BookmarkedArticle.from_bookmark(record, bookmarked_at=bookmarked_at)
        for record, bookmarked_at in result.items
    ]
    return DataResponse(data=Page.of(items, total=result.total, params=page))
