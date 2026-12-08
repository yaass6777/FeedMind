"""Recognising specific PostgreSQL errors raised through SQLAlchemy."""

from sqlalchemy.exc import IntegrityError

# PostgreSQL SQLSTATE for unique_violation.
UNIQUE_VIOLATION = "23505"


def is_unique_violation(error: IntegrityError, constraint_name: str) -> bool:
    """True only for a unique violation of exactly ``constraint_name``.

    Any other integrity error (other constraint, NOT NULL, FK, CHECK, ...) returns
    False, so callers can translate just the case they expect and re-raise the rest.
    """
    original = error.orig
    diag = getattr(original, "diag", None)
    return (
        getattr(original, "sqlstate", None) == UNIQUE_VIOLATION
        and getattr(diag, "constraint_name", None) == constraint_name
    )
