"""Ingest every active source, one after another.

``ingest_all_sources`` only orchestrates. ``ingest_source`` does all the work for
one source and owns that source's transactions (T1, T2 and T3), so nothing here
commits, rolls back or begins a transaction.

Each source gets a session of its own, closed as soon as the source is done, so
nothing one source leaves behind (a failed transaction, a broken connection,
expired objects) reaches the next. The list of sources is read first, as plain
snapshots, in a session that is closed before any source is processed.

An unexpected exception from one source is kept in the summary, intact, and the
run goes on with the next source. ``KeyboardInterrupt`` and ``SystemExit`` are not
caught: they stop the run.
"""

from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.ingestion.fetcher import fetch_feed
from app.models.enums import FetchStatus
from app.repositories import source as source_repository
from app.services import ingestion as ingestion_service
from app.services.ingestion import FeedFetcher, IngestionResult


@dataclass(frozen=True, slots=True)
class SourceIngestionError:
    """An unexpected exception raised while ingesting one source.

    ``ingest_source`` has already tried to mark the source's fetch log FAILED; the
    exception itself (with its traceback and any notes) is kept for the caller.
    """

    source_id: int
    error: Exception


@dataclass(frozen=True, slots=True)
class IngestionRunSummary:
    """What one run did, in processing order.

    ``results`` holds every recorded outcome, including ordinary FAILED attempts;
    ``errors`` holds the sources that raised instead of returning a result.
    """

    sources_selected: int
    results: tuple[IngestionResult, ...]
    errors: tuple[SourceIngestionError, ...]

    @property
    def processed(self) -> int:
        """Sources attempted: results plus unexpected exceptions."""
        return len(self.results) + len(self.errors)

    @property
    def succeeded(self) -> int:
        return self._count(FetchStatus.SUCCESS)

    @property
    def partial(self) -> int:
        return self._count(FetchStatus.PARTIAL)

    @property
    def failed(self) -> int:
        """Ordinary FAILED results (unexpected exceptions are ``error_count``)."""
        return self._count(FetchStatus.FAILED)

    @property
    def error_count(self) -> int:
        return len(self.errors)

    def _count(self, status: FetchStatus) -> int:
        return sum(1 for result in self.results if result.status is status)


def ingest_all_sources(
    session_factory: Callable[[], Session],
    *,
    fetch: FeedFetcher = fetch_feed,
) -> IngestionRunSummary:
    """Ingest every active source in id order, each with a fresh session.

    ``session_factory`` returns a new ``Session`` on each call (for example the
    application's ``sessionmaker``). ``fetch`` is passed to ``ingest_source``
    unchanged.

    If the active sources cannot be listed, that exception propagates: nothing has
    been processed, so there is no summary to return. After that, a source that
    raises is recorded in ``errors`` and the next source is processed; sources
    are not retried.
    """
    with session_factory() as db:
        sources = tuple(source_repository.list_active_for_ingestion(db))

    results: list[IngestionResult] = []
    errors: list[SourceIngestionError] = []
    for source in sources:
        try:
            with session_factory() as db:
                result = ingestion_service.ingest_source(db, source=source, fetch=fetch)
        except Exception as error:  # noqa: BLE001 - kept in the summary, not swallowed
            errors.append(SourceIngestionError(source_id=source.id, error=error))
        else:
            results.append(result)

    return IngestionRunSummary(
        sources_selected=len(sources),
        results=tuple(results),
        errors=tuple(errors),
    )
