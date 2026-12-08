"""Password hashing and JWT access-token primitives.

Pure utilities: no database access, no FastAPI dependencies and no endpoints.

- Passwords are hashed with Argon2 through ``pwdlib``'s recommended settings.
  Plaintext passwords are never stored, logged or included in error messages.
- Access tokens are HMAC-signed JWTs using the application's ``SECRET_KEY``.
  Every failure to validate a token raises :class:`InvalidTokenError`, whose
  message never contains the token or any secret.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt
from pwdlib import PasswordHash
from pwdlib.exceptions import PwdlibError

from app.core.config import Settings, get_settings
from app.core.datetime_utils import utc_now

# PasswordHash.recommended() is Argon2id with pwdlib's current defaults.
_password_hash = PasswordHash.recommended()


_INVALID_TOKEN_MESSAGE = "Invalid or expired token"


class InvalidTokenError(Exception):
    """The token is expired, malformed, wrongly signed or lacks required claims."""


@dataclass(frozen=True, slots=True)
class TokenPayload:
    """Validated claims of an access token."""

    subject: str
    expires_at: datetime
    issued_at: datetime


def hash_password(password: str) -> str:
    """Return a salted Argon2 hash of ``password`` (safe to store)."""
    return _password_hash.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Return True if ``password`` matches ``password_hash``.

    A malformed or unrecognised stored hash is treated as a mismatch rather than
    raised, so callers have a single failure path.
    """
    try:
        return _password_hash.verify(password, password_hash)
    except PwdlibError:
        return False


def create_access_token(
    subject: str | int,
    *,
    expires_delta: timedelta | None = None,
    settings: Settings | None = None,
) -> str:
    """Create a signed JWT whose ``sub`` is ``subject`` (e.g. the user id).

    The token expires after ``expires_delta`` or, by default, after
    ``settings.access_token_expire_minutes``.
    """
    settings = settings or get_settings()
    subject = str(subject)
    if not subject:
        raise ValueError("Token subject must not be empty")

    issued_at = utc_now()
    expires_at = issued_at + (
        expires_delta
        if expires_delta is not None
        else timedelta(minutes=settings.access_token_expire_minutes)
    )
    return jwt.encode(
        {"sub": subject, "iat": issued_at, "exp": expires_at},
        settings.secret_key.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )


def decode_access_token(
    token: str, *, settings: Settings | None = None
) -> TokenPayload:
    """Validate ``token`` and return its claims.

    Raises:
        InvalidTokenError: the token is expired, malformed, signed with another
            key or algorithm, or is missing a usable ``sub``/``exp``/``iat``.
    """
    settings = settings or get_settings()
    try:
        claims = jwt.decode(
            token,
            settings.secret_key.get_secret_value(),
            # Pin the algorithm: never trust the token's own header.
            algorithms=[settings.jwt_algorithm],
            options={"require": ["sub", "exp", "iat"]},
        )
    except (jwt.PyJWTError, TypeError, OverflowError, ValueError):
        # PyJWT converts ``exp``/``iat`` with int(); depending on the version,
        # inf/NaN or container values can surface as OverflowError, ValueError or
        # TypeError instead of a PyJWTError. All of them mean "invalid token".
        # Deliberately drop the original exception (and its text) from the chain.
        raise InvalidTokenError(_INVALID_TOKEN_MESSAGE) from None

    subject = claims["sub"]
    if not isinstance(subject, str) or not subject:
        raise InvalidTokenError(_INVALID_TOKEN_MESSAGE)
    return TokenPayload(
        subject=subject,
        expires_at=_timestamp_to_datetime(claims["exp"]),
        issued_at=_timestamp_to_datetime(claims["iat"]),
    )


def _timestamp_to_datetime(value: object) -> datetime:
    """Convert a numeric JWT timestamp claim to an aware UTC datetime.

    PyJWT does not guarantee numeric types (it accepts, for example, a string
    ``exp`` or a boolean ``iat``), and ``datetime.fromtimestamp`` raises
    ``OverflowError``/``OSError``/``ValueError`` for out-of-range or non-finite
    values. Every such case becomes :class:`InvalidTokenError`.
    """
    # bool is an int subclass, but True/False are not timestamps.
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise InvalidTokenError(_INVALID_TOKEN_MESSAGE)
    try:
        return datetime.fromtimestamp(value, UTC)
    except (OverflowError, OSError, ValueError):
        raise InvalidTokenError(_INVALID_TOKEN_MESSAGE) from None
