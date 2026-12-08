"""The authenticated user's feedback on articles.

``PUT``/``DELETE /articles/{article_id}/feedback`` and ``GET /users/me/feedback``.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.v1.articles import ArticleId, article_not_found
from app.core.dependencies import get_current_user
from app.core.errors import ApiError
from app.db.session import get_db
from app.models.user import User
from app.schemas.interaction import FeedbackArticle, FeedbackPublic, SetFeedbackRequest
from app.schemas.pagination import Page, PaginationParams
from app.schemas.response import DataResponse, error_responses
from app.services import feedback as feedback_service
from app.services.article import ArticleNotFoundError

router = APIRouter(tags=["feedback"])


@router.put(
    "/articles/{article_id}/feedback",
    response_model=DataResponse[FeedbackPublic],
    responses=error_responses(401, 404, 422),
)
def set_feedback(
    article_id: ArticleId,
    body: SetFeedbackRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> DataResponse[FeedbackPublic]:
    """Set your feedback (LIKE, DISLIKE or DISMISS), replacing any earlier one.

    DISMISS hides the article from your feed (it stays browsable). Sending the
    same type again changes nothing.
    """
    try:
        stored = feedback_service.set_feedback(
            db,
            user_id=user.id,
            article_id=article_id,
            feedback_type=body.feedback_type,
        )
    except ArticleNotFoundError:
        raise article_not_found() from None
    return DataResponse(
        data=FeedbackPublic(
            article_id=article_id,
            feedback_type=stored.feedback_type,
            created_at=stored.created_at,
            updated_at=stored.updated_at,
        )
    )


@router.delete(
    "/articles/{article_id}/feedback",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=error_responses(401, 404, 422),
)
def remove_feedback(
    article_id: ArticleId,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> None:
    """Remove your feedback on the article (a dismissed article returns to your feed)."""
    try:
        feedback_service.remove_feedback(db, user_id=user.id, article_id=article_id)
    except ArticleNotFoundError:
        raise article_not_found() from None
    except feedback_service.NoFeedbackError:
        raise ApiError(
            status.HTTP_404_NOT_FOUND,
            "FEEDBACK_NOT_FOUND",
            "You have not given feedback on this article.",
        ) from None


@router.get(
    "/users/me/feedback",
    response_model=DataResponse[Page[FeedbackArticle]],
    responses=error_responses(401, 422),
)
def list_feedback(
    page: Annotated[PaginationParams, Query()],
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> DataResponse[Page[FeedbackArticle]]:
    """Articles you gave feedback on, most recently changed first."""
    result = feedback_service.list_feedback(
        db, user_id=user.id, limit=page.limit, offset=page.offset
    )
    items = [
        FeedbackArticle.from_feedback(record, feedback_updated_at=updated_at)
        for record, updated_at in result.items
    ]
    return DataResponse(data=Page.of(items, total=result.total, params=page))
