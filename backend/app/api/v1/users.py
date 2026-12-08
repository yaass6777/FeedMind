from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.v1.auth import email_already_registered
from app.core.dependencies import get_current_user
from app.db.session import get_db
from app.models.user import User
from app.schemas.profile import UpdateProfileRequest
from app.schemas.response import DataResponse, error_responses
from app.schemas.user import UserPublic
from app.services import auth as auth_service
from app.services import user as user_service

router = APIRouter(prefix="/users", tags=["users"])


@router.get(
    "/me",
    response_model=DataResponse[UserPublic],
    responses=error_responses(401),
)
def read_current_user(
    user: Annotated[User, Depends(get_current_user)],
) -> DataResponse[UserPublic]:
    """Return the authenticated user's public profile.

    Read-only: ``get_current_user`` has already loaded the user, so nothing is
    queried or written here.
    """
    return DataResponse(data=UserPublic.model_validate(user))


@router.patch(
    "/me",
    response_model=DataResponse[UserPublic],
    responses=error_responses(401, 409, 422),
)
def update_current_user(
    payload: UpdateProfileRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> DataResponse[UserPublic]:
    """Update the authenticated user's ``name`` and/or ``email``."""
    try:
        updated = user_service.update_profile(
            db, user, name=payload.name, email=payload.email
        )
    except auth_service.EmailAlreadyRegisteredError:
        raise email_already_registered() from None
    return DataResponse(data=UserPublic.model_validate(updated))
