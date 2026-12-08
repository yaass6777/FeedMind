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


def _as_utc(value: datetime) -> datetime:
    # TIMESTAMPTZ arrives in the connection's time zone; the API contract
    # (master spec 9.1) is ISO 8601 in UTC.
    return value.astimezone(UTC)


# A response-schema datetime field, converted to UTC when the model is built.
UtcDatetime = Annotated[datetime, AfterValidator(_as_utc)]
