"""User profile business logic. This layer owns the transaction (commit/rollback)."""

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.user import User
from app.repositories import user as user_repository
from app.services import auth as auth_service


def update_profile(
    db: Session, user: User, *, name: str | None = None, email: str | None = None
) -> User:
    """Apply the supplied profile changes to ``user`` and commit them.

    ``None`` means "not supplied". Fields equal to the current value are skipped;
    if nothing changes there is no write and no commit (a no-op).

    Raises:
        EmailAlreadyRegisteredError: another account already has the normalized
            email, found up front or reported by the unique constraint when a
            concurrent request wins the race.

    Like registration, the whole operation runs in one transaction that is rolled
    back before any failure propagates.
    """
    try:
        changes: dict[str, str] = {}
        if name is not None and name != user.name:
            changes["name"] = name
        if email is not None:
            normalized = auth_service.normalize_email(email)
            if normalized != user.email:
                existing = user_repository.get_by_email(db, normalized)
                if existing is not None and existing.id != user.id:
                    raise auth_service.EmailAlreadyRegisteredError
                changes["email"] = normalized

        if not changes:
            return user

        user_repository.update_profile(db, user, **changes)
        db.commit()
    except IntegrityError as error:
        db.rollback()
        if auth_service.is_duplicate_email_error(error):
            # The constraint is the final guard against concurrent duplicates.
            raise auth_service.EmailAlreadyRegisteredError from None
        raise
    except Exception:
        db.rollback()
        raise
    return user
