"""The authenticated user's category preferences: ``/users/me/preferences``."""

from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user
from app.core.errors import ApiError
from app.db.session import get_db
from app.models.category import Category
from app.models.user import User
from app.schemas.category import PreferencesPublic, ReplacePreferencesRequest
from app.schemas.response import DataResponse, error_responses
from app.schemas.source import CategorySummary
from app.services import preference as preference_service

router = APIRouter(prefix="/users/me/preferences", tags=["preferences"])


def _public(categories: list[Category]) -> DataResponse[PreferencesPublic]:
    return DataResponse(
        data=PreferencesPublic(
            categories=[CategorySummary.model_validate(c) for c in categories]
        )
    )


@router.get(
    "",
    response_model=DataResponse[PreferencesPublic],
    responses=error_responses(401),
)
def get_preferences(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> DataResponse[PreferencesPublic]:
    """The categories the authenticated user has selected (possibly none)."""
    return _public(preference_service.get_preferences(db, user_id=user.id))


@router.put(
    "",
    response_model=DataResponse[PreferencesPublic],
    responses=error_responses(401, 422),
)
def replace_preferences(
    payload: ReplacePreferencesRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> DataResponse[PreferencesPublic]:
    """Replace the whole selection; an empty list clears it."""
    try:
        categories = preference_service.replace_preferences(
            db, user_id=user.id, category_ids=payload.category_ids
        )
    except preference_service.UnknownCategoryError:
        raise ApiError(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "UNKNOWN_CATEGORY",
            "One or more of the selected categories do not exist.",
        ) from None
    return _public(categories)
