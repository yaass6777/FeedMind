from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import ApiError
from app.db.session import get_db
from app.schemas.auth import LoginRequest, LoginResponse, RegisterRequest
from app.schemas.response import DataResponse, error_responses
from app.schemas.user import UserPublic
from app.services import auth as auth_service

router = APIRouter(prefix="/auth", tags=["auth"])


def email_already_registered() -> ApiError:
    """The 409 for an email another account has, shared by register and profile."""
    return ApiError(
        status.HTTP_409_CONFLICT,
        "EMAIL_ALREADY_REGISTERED",
        "An account with this email already exists.",
    )


@router.post(
    "/register",
    status_code=status.HTTP_201_CREATED,
    response_model=DataResponse[UserPublic],
    responses=error_responses(409, 422),
)
def register(
    payload: RegisterRequest, db: Annotated[Session, Depends(get_db)]
) -> DataResponse[UserPublic]:
    """Create a user account. Public: no authentication is required."""
    try:
        user = auth_service.register_user(
            db, name=payload.name, email=payload.email, password=payload.password
        )
    except auth_service.EmailAlreadyRegisteredError:
        raise email_already_registered() from None
    return DataResponse(data=UserPublic.model_validate(user))


@router.post(
    "/login",
    response_model=DataResponse[LoginResponse],
    responses=error_responses(401, 422),
)
def login(
    payload: LoginRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
) -> DataResponse[LoginResponse]:
    """Exchange email and password for an access token. Public; read-only."""
    settings: Settings = request.app.state.settings
    try:
        result = auth_service.authenticate_user(
            db, email=payload.email, password=payload.password, settings=settings
        )
    except auth_service.InvalidCredentialsError:
        # Identical for unknown email, wrong password and inactive account.
        raise ApiError(
            status.HTTP_401_UNAUTHORIZED,
            "INVALID_CREDENTIALS",
            "Invalid email or password.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from None
    return DataResponse(
        data=LoginResponse(
            access_token=result.access_token,
            expires_in=result.expires_in,
            user=UserPublic.model_validate(result.user),
        )
    )
