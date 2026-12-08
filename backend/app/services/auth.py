"""Authentication business logic. This layer owns the transaction (commit/rollback).

``register_user`` writes and so commits/rolls back. ``authenticate_user`` is
read-only: it never commits, rolls back or modifies the user.
"""

from dataclasses import dataclass
from datetime import timedelta
from functools import cache

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.security import create_access_token, hash_password, verify_password
from app.db.errors import is_unique_violation
from app.models.user import User
from app.repositories import user as user_repository

_EMAIL_CONSTRAINT = "uq_users_email"


class EmailAlreadyRegisteredError(Exception):
    """An account with this (normalized) email already exists."""


def normalize_email(email: str) -> str:
    """The stored form of an email: surrounding whitespace removed, lower-cased."""
    return email.strip().lower()


def is_duplicate_email_error(error: IntegrityError) -> bool:
    """True only for SQLSTATE 23505 on the users.email unique constraint."""
    return is_unique_violation(error, _EMAIL_CONSTRAINT)


def register_user(db: Session, *, name: str, email: str, password: str) -> User:
    """Create an account and commit it.

    Raises:
        EmailAlreadyRegisteredError: the normalized email is already registered,
            either found up front or reported by the unique constraint when a
            concurrent registration wins the race.

    The whole operation runs inside one transaction: whatever fails, including
    the up-front duplicate check, the transaction is rolled back exactly once
    before the exception propagates.
    """
    try:
        normalized = normalize_email(email)
        if user_repository.get_by_email(db, normalized) is not None:
            raise EmailAlreadyRegisteredError

        password_hash = hash_password(password)
        user = user_repository.create(
            db, name=name, email=normalized, password_hash=password_hash
        )
        db.commit()
    except IntegrityError as error:
        db.rollback()
        if is_duplicate_email_error(error):
            # The constraint is the final guard against concurrent duplicates.
            # Drop the database error so none of its detail can propagate.
            raise EmailAlreadyRegisteredError from None
        raise
    except Exception:
        # Includes the up-front EmailAlreadyRegisteredError above.
        db.rollback()
        raise
    return user


class InvalidCredentialsError(Exception):
    """Unknown email, wrong password or inactive account.

    One error for all three, so callers (and clients) cannot tell them apart.
    """


@dataclass(frozen=True, slots=True)
class LoginResult:
    user: User
    access_token: str
    expires_in: int  # seconds


@cache
def _dummy_password_hash() -> str:
    """A valid Argon2 hash of a throwaway password, created on first use.

    Verifying against it when the email is unknown makes that path cost the same
    as a real verification, so response time does not reveal which emails exist.
    """
    return hash_password("feedmind-timing-equalisation-password")


def authenticate_user(
    db: Session, *, email: str, password: str, settings: Settings
) -> LoginResult:
    """Check credentials and issue an access token. Read-only.

    Raises:
        InvalidCredentialsError: the email is unknown, the password is wrong, or
            the account is inactive.

    A password verification runs in every case (against a dummy hash when there
    is no such user, and also for inactive accounts) so the outcome and timing do
    not distinguish the failures. The token lifetime and ``expires_in`` come from
    the same value, derived from the application settings.
    """
    user = user_repository.get_by_email(db, normalize_email(email))
    stored_hash = user.password_hash if user is not None else _dummy_password_hash()
    password_ok = verify_password(password, stored_hash)
    if user is None or not password_ok or not user.is_active:
        raise InvalidCredentialsError

    lifetime = timedelta(minutes=settings.access_token_expire_minutes)
    access_token = create_access_token(
        user.id, expires_delta=lifetime, settings=settings
    )
    return LoginResult(
        user=user,
        access_token=access_token,
        expires_in=int(lifetime.total_seconds()),
    )
