"""User persistence. Database operations only: never commits or rolls back."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.user import User


def get_by_email(db: Session, email: str) -> User | None:
    """Return the user whose stored (normalized) email equals ``email``, if any."""
    return db.scalar(select(User).where(User.email == email))


def create(db: Session, *, name: str, email: str, password_hash: str) -> User:
    """Add a user and flush, so database defaults and constraints apply now.

    The flush raises ``IntegrityError`` on a duplicate email. Ending the
    transaction is the caller's (the service's) responsibility.
    """
    user = User(name=name, email=email, password_hash=password_hash)
    db.add(user)
    db.flush()
    return user


def update_profile(
    db: Session, user: User, *, name: str | None = None, email: str | None = None
) -> User:
    """Set the given profile fields (None = leave unchanged) and flush.

    Only ``name`` and ``email`` can be changed here. The flush raises
    ``IntegrityError`` on a duplicate email; ending the transaction is the
    caller's (the service's) responsibility.
    """
    if name is not None:
        user.name = name
    if email is not None:
        user.email = email
    db.flush()
    return user
