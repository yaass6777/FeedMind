"""Reusable FastAPI dependencies.

``get_current_user`` authenticates a request from its ``Authorization: Bearer``
header and returns the matching active :class:`~app.models.user.User`.

Every authentication failure raises the same ``HTTPException`` (401,
``WWW-Authenticate: Bearer``, fixed detail), which :mod:`app.core.errors` renders
as the ``UNAUTHORIZED`` error envelope. Using one response for every failure
reason means a caller cannot tell a bad token from an unknown or deactivated
account.
"""

import re
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.security import InvalidTokenError, decode_access_token
from app.db.base import BIGINT_MAX
from app.db.session import get_db
from app.models.user import User

# auto_error=False: a missing/non-Bearer header yields None, so that case is
# reported through the same _credentials_error() as every other failure.
bearer_scheme = HTTPBearer(auto_error=False)

# Canonical positive integer as produced by str(user.id): ASCII digits only
# (str.isdigit() would also accept characters such as "²"), no sign, no leading
# zeros, no whitespace.
_USER_ID_PATTERN = re.compile(r"[1-9][0-9]{0,18}")


def _credentials_error() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _parse_user_id(subject: str) -> int:
    """Convert a token subject into a BIGINT-safe user id or raise a 401."""
    if not _USER_ID_PATTERN.fullmatch(subject):
        raise _credentials_error()
    user_id = int(subject)
    if user_id > BIGINT_MAX:
        raise _credentials_error()
    return user_id


def get_current_user(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    db: Annotated[Session, Depends(get_db)],
) -> User:
    """Return the active user identified by the request's Bearer access token.

    The token is verified with the settings of the running application
    (``request.app.state.settings``, set by ``create_app()``), so the signing key
    and algorithm always match the app that issued the token.

    The user id comes only from the validated token's ``sub`` claim, never from
    request parameters or bodies. The session is only read from, never committed.

    Raises:
        HTTPException: 401 with ``WWW-Authenticate: Bearer`` if the credentials
            are missing, the token is invalid or expired, the subject is not a
            valid user id, the user does not exist, or the user is inactive.
    """
    if credentials is None:
        raise _credentials_error()

    settings: Settings = request.app.state.settings
    try:
        payload = decode_access_token(credentials.credentials, settings=settings)
    except InvalidTokenError:
        raise _credentials_error() from None

    user_id = _parse_user_id(payload.subject)
    user = db.scalar(select(User).where(User.id == user_id))
    if user is None or not user.is_active:
        raise _credentials_error()
    return user
