"""Source catalog queries. Database operations only: never commits or rolls back.

Catalog queries return ``(source, is_followed)`` pairs. ``is_followed`` is a
correlated ``EXISTS`` on ``user_sources`` evaluated inside the same SELECT, and the
category is loaded by the same JOIN, so listing a page costs one query however
many sources it contains (no N+1).
"""

from dataclasses import dataclass
from typing import Any, Final

from sqlalchemy import ColumnElement, Select, exists, func, select, true, update
from sqlalchemy.orm import Session, contains_eager

from app.models.source import Source
from app.models.user_source import UserSource


class _Unchanged:
    """Type of ``UNCHANGED``: leave a stored value as it is (distinct from None)."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "UNCHANGED"


UNCHANGED: Final = _Unchanged()


@dataclass(frozen=True, slots=True)
class IngestionSource:
    """What the ingestion worker needs to fetch one source.

    A plain snapshot rather than an ORM ``Source``: the worker commits between
    sources, which would expire loaded ORM objects and make each attribute access
    a new query.
    """

    id: int
    name: str
    feed_url: str
    category_id: int
    etag: str | None
    last_modified: str | None


def _is_followed_by(user_id: int) -> ColumnElement[bool]:
    return (
        exists()
        .where(UserSource.user_id == user_id, UserSource.source_id == Source.id)
        .label("is_followed")
    )


def _active_catalog(user_id: int) -> Select[tuple[Source, bool]]:
    return (
        select(Source, _is_followed_by(user_id))
        .join(Source.category)
        .options(contains_eager(Source.category))
        .where(Source.is_active == true())
    )


def count_active(db: Session) -> int:
    """Number of sources in the catalog (active sources only)."""
    return db.scalar(
        select(func.count()).select_from(Source).where(Source.is_active == true())
    )


def list_active(
    db: Session, *, user_id: int, limit: int, offset: int
) -> list[tuple[Source, bool]]:
    """One page of active sources ordered by ``name, id`` (stable for paging)."""
    statement = (
        _active_catalog(user_id)
        .order_by(Source.name, Source.id)
        .limit(limit)
        .offset(offset)
    )
    return [(source, followed) for source, followed in db.execute(statement)]


def get_active(
    db: Session, *, source_id: int, user_id: int
) -> tuple[Source, bool] | None:
    """The active source with ``source_id``, or None if missing or inactive."""
    row = db.execute(_active_catalog(user_id).where(Source.id == source_id)).first()
    if row is None:
        return None
    source, followed = row
    return source, followed


# --- Ingestion worker ---------------------------------------------------------------------


def list_active_for_ingestion(db: Session) -> list[IngestionSource]:
    """Every active source, ordered by id, for the ingestion worker.

    Unlike the catalog queries this is not paginated and has no user or category
    join; it is served by the partial index ``ix_sources_active``.
    """
    rows = db.execute(
        select(
            Source.id,
            Source.name,
            Source.feed_url,
            Source.category_id,
            Source.etag,
            Source.last_modified,
        )
        .where(Source.is_active == true())
        .order_by(Source.id)
    )
    return [IngestionSource(*row) for row in rows]


def update_fetch_state(
    db: Session,
    *,
    source_id: int,
    succeeded: bool,
    etag: str | None | _Unchanged = UNCHANGED,
    last_modified: str | None | _Unchanged = UNCHANGED,
    record_attempt: bool = True,
) -> bool:
    """Record fetch bookkeeping on the source row; True if the source exists.

    ``last_attempted_at`` is set unless ``record_attempt`` is False; pass False
    when finishing an attempt whose start is already recorded, so the column keeps
    the start time. ``last_successful_at`` is set when ``succeeded``. Timestamps
    are the database's ``now()`` (the transaction's time, so the service decides
    them by where it commits). With neither flag there is nothing to record, which
    is a ``ValueError``.

    ``etag`` and ``last_modified`` replace the stored validators only when passed:
    a value stores it, ``None`` clears it (a fresh 200 response without the
    header), and ``UNCHANGED`` (the default) keeps what is stored (a 304, or any
    failure). Validators belong to successfully fetched content, so passing one
    for a failed attempt is a ``ValueError``.
    """
    if not record_attempt and not succeeded:
        raise ValueError("nothing to record: no attempt and no success")
    values: dict[str, Any] = {}
    if record_attempt:
        values["last_attempted_at"] = func.now()
    if succeeded:
        values["last_successful_at"] = func.now()
    for column, value in (("etag", etag), ("last_modified", last_modified)):
        if isinstance(value, _Unchanged):
            continue
        if not succeeded:
            raise ValueError("validators can only be stored for a successful fetch")
        values[column] = value
    result = db.execute(
        update(Source)
        .where(Source.id == source_id)
        .values(**values)
        .execution_options(synchronize_session="fetch")
    )
    return result.rowcount > 0
