"""UTC time helpers.

Application-set timestamps must be timezone-aware UTC. Never use naive
``datetime.now()`` / ``datetime.utcnow()`` for persisted values.
"""

from datetime import UTC, datetime
from typing import Annotated

from pydantic import AfterValidator


def utc_now() -> datetime:
    """Return the current time as a timezone-aware UTC datetime."""
    return datetime.now(UTC)


def require_aware(value: datetime, name: str) -> datetime:
    """Return ``value`` unchanged; raise ``ValueError`` if it is naive.

    Naive and aware datetimes cannot be compared, and two naive ones may be in
    different (unknown) time zones, so time arithmetic only accepts aware ones.
    """
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware datetime")
    return value


def _as_utc(value: datetime) -> datetime:
    # TIMESTAMPTZ arrives in the connection's time zone; the API contract
    # (master spec 9.1) is ISO 8601 in UTC.
    return value.astimezone(UTC)


# A response-schema datetime field, converted to UTC when the model is built.
UtcDatetime = Annotated[datetime, AfterValidator(_as_utc)]
