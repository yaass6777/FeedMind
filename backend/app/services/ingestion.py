"""Ingest one RSS/Atom source: fetch, parse, store, and record the outcome.

``ingest_source`` owns its transactions and uses three:

- **T1, start the attempt:** create the RUNNING fetch log and set
  ``last_attempted_at``, then commit, so the attempt is on record before any
  network activity.
- **Network:** the session has no open transaction (and holds no connection)
  while the feed is fetched.
- **T2, process and finalise:** articles, mappings, categories, the final log
  status and, on success, the source's success time and validators are committed
  together, or not at all. ``last_attempted_at`` is only ever written by T1.
- **T3, only if T2 raised:** after rolling T2 back, mark the (already committed)
  log FAILED and re-raise the original exception.

Expected failures (the feed cannot be fetched, or is unreadable) are not
exceptions: they are recorded and returned as a FAILED result. Exceptions mean
something unexpected went wrong. ``KeyboardInterrupt`` and ``SystemExit`` are not
caught, so an interrupted attempt keeps its RUNNING log.
"""

import contextlib
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Protocol

from sqlalchemy.orm import Session

from app.ingestion.fetcher import FetchOutcome, FetchResult, fetch_feed
from app.ingestion.parser import ParsedEntry, ParseResult, parse_feed
from app.models.enums import FetchStatus
from app.repositories import article as article_repository
from app.repositories import fetch_log as fetch_log_repository
from app.repositories import source as source_repository
from app.repositories.article import SourceLinkOutcome
from app.repositories.source import IngestionSource

MAX_ENTRIES_PER_FETCH: Final = 100


class FeedFetcher(Protocol):
    """What the service needs from ``fetch_feed`` (injectable for tests)."""

    def __call__(
        self, url: str, *, etag: str | None, last_modified: str | None
    ) -> FetchResult: ...


class IngestionConflictError(Exception):
    """Another writer changed this attempt's data while it was being processed."""


@dataclass(frozen=True, slots=True)
class IngestionResult:
    """The outcome of one attempt, as recorded in its fetch log."""

    source_id: int
    log_id: int
    status: FetchStatus
    http_status_code: int | None
    articles_found: int  # valid entries selected after the cap
    articles_added: int  # newly created Article rows (not source mappings)
    error_message: str | None


@dataclass(slots=True)
class _Progress:
    """What is known so far, so a failure can still record it."""

    http_status_code: int | None = None
    articles_found: int = 0


def select_entries(entries: Sequence[ParsedEntry]) -> list[ParsedEntry]:
    """The newest ``MAX_ENTRIES_PER_FETCH`` entries.

    Ordered by ``published_at`` descending, undated entries last. Entries with the
    same date, and undated entries, keep their feed order (the sort is stable,
    also in reverse).
    """
    dated = sorted(
        (entry for entry in entries if entry.published_at is not None),
        key=lambda entry: entry.published_at,
        reverse=True,
    )
    undated = [entry for entry in entries if entry.published_at is None]
    return (dated + undated)[:MAX_ENTRIES_PER_FETCH]


def deduplicate_entries(entries: Sequence[ParsedEntry]) -> list[ParsedEntry]:
    """Drop entries whose GUID or canonical URL an earlier kept entry already has."""
    guids: set[str] = set()
    urls: set[str] = set()
    kept = []
    for entry in entries:
        if entry.canonical_url in urls or entry.external_guid in guids:
            continue
        urls.add(entry.canonical_url)
        if entry.external_guid is not None:
            guids.add(entry.external_guid)
        kept.append(entry)
    return kept


def _store_entries(
    db: Session, *, source: IngestionSource, entries: Sequence[ParsedEntry]
) -> int:
    """Store the entries for the source; return how many articles were created.

    Identity: a GUID the source has already used names its article, whatever URL
    the feed reports now; otherwise the canonical URL decides.
    """
    known_guids = article_repository.get_source_mappings_by_guids(
        db,
        source_id=source.id,
        external_guids=[e.external_guid for e in entries if e.external_guid],
    )
    known_urls = article_repository.get_by_canonical_urls(
        db,
        canonical_urls=[
            e.canonical_url for e in entries if e.external_guid not in known_guids
        ],
    )

    added = 0
    for entry in entries:
        mapping = known_guids.get(entry.external_guid)
        if mapping is not None:  # already mapped: no new mapping or category
            article_repository.fill_missing_metadata(
                db, article_id=mapping.article_id, description=entry.description
            )
            continue

        article = known_urls.get(entry.canonical_url)
        created = False
        if article is None:
            inserted = article_repository.insert_article(
                db,
                canonical_url=entry.canonical_url,
                original_url=entry.original_url,
                title=entry.title,
                description=entry.description,
                author=entry.author,
                published_at=entry.published_at,
            )
            article, created = inserted.article, inserted.created
        if created:
            added += 1
        else:
            article_repository.fill_missing_metadata(
                db, article_id=article.id, description=entry.description
            )

        link = article_repository.add_source_mapping(
            db,
            article_id=article.id,
            source_id=source.id,
            external_guid=entry.external_guid,
        )
        if link.outcome is SourceLinkOutcome.GUID_CONFLICT:
            # The GUID was free when looked up above, so someone else has just
            # taken it. Failing T2 undoes any article created for this entry.
            raise IngestionConflictError("external GUID taken concurrently")
        if link.outcome is SourceLinkOutcome.CREATED:
            article_repository.assign_category(
                db, article_id=article.id, category_id=source.category_id
            )
    return added


def _partial_message(parsed: ParseResult) -> str:
    """Why a processed feed is only PARTIAL (reason names and counts only)."""
    parts = []
    if parsed.skipped:
        reasons = Counter(skipped.reason for skipped in parsed.skipped)
        detail = ", ".join(f"{name}={count}" for name, count in sorted(reasons.items()))
        parts.append(f"{len(parsed.skipped)} entries skipped ({detail})")
    if parsed.is_malformed:
        parts.append("feed is malformed")
    return "; ".join(parts)


def _finalise(
    db: Session,
    *,
    source: IngestionSource,
    result: IngestionResult,
    validators: FetchResult | None,
) -> None:
    """Write the final log status and the source bookkeeping (not committed).

    ``validators`` is the fetch result of a successfully processed attempt; None
    means the attempt failed, so the source row is left as T1 wrote it (success
    time and validators unchanged). ``last_attempted_at`` keeps the start time.
    """
    finished = fetch_log_repository.finish(
        db,
        log_id=result.log_id,
        status=result.status,
        http_status_code=result.http_status_code,
        articles_found=result.articles_found,
        articles_added=result.articles_added,
        error_message=result.error_message,
    )
    if not finished:  # a finished log is never overwritten
        raise IngestionConflictError("fetch log is no longer RUNNING")
    if validators is not None:
        source_repository.update_fetch_state(
            db,
            source_id=source.id,
            succeeded=True,
            etag=validators.etag,
            last_modified=validators.last_modified,
            record_attempt=False,
        )


def _process(
    db: Session,
    *,
    source: IngestionSource,
    log_id: int,
    fetched: FetchResult,
    progress: _Progress,
) -> IngestionResult:
    """T2 without its commit: turn the fetch result into stored data and status."""
    added = 0
    succeeded = True
    message = None
    status = FetchStatus.SUCCESS

    if fetched.outcome is FetchOutcome.FAILED:
        succeeded, status = False, FetchStatus.FAILED
        message = f"{fetched.error_code}: {fetched.error_message}"
    elif fetched.outcome is FetchOutcome.OK:
        parsed = parse_feed(fetched.content or b"", content_type=fetched.content_type)
        if parsed.is_malformed and not parsed.entries:
            succeeded, status = False, FetchStatus.FAILED
            message = "malformed_feed: no usable entries"
        elif not parsed.is_feed:  # e.g. an HTML page, other XML or an empty body
            succeeded, status = False, FetchStatus.FAILED
            message = "not_a_feed: not an RSS or Atom document"
        else:
            selected = select_entries(parsed.entries)
            progress.articles_found = len(selected)
            added = _store_entries(
                db, source=source, entries=deduplicate_entries(selected)
            )
            if parsed.skipped or parsed.is_malformed:
                status = FetchStatus.PARTIAL
                message = _partial_message(parsed)
    # NOT_MODIFIED (304): a success with nothing to process.

    result = IngestionResult(
        source_id=source.id,
        log_id=log_id,
        status=status,
        http_status_code=fetched.status_code,
        articles_found=progress.articles_found,
        articles_added=added,
        error_message=message,
    )
    _finalise(
        db, source=source, result=result, validators=fetched if succeeded else None
    )
    return result


def _start_attempt(db: Session, *, source: IngestionSource) -> int:
    """T1: commit a RUNNING log and the attempt time; return the log id."""
    try:
        # A plain int: the commit expires the ORM object.
        log_id = fetch_log_repository.create_running(db, source_id=source.id).id
        source_repository.update_fetch_state(db, source_id=source.id, succeeded=False)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return log_id


def _record_failure(
    db: Session,
    *,
    log_id: int,
    progress: _Progress,
    error: Exception,
) -> None:
    """T3: mark the RUNNING log FAILED. A log already finished is left alone.

    The source row needs no write: T1 recorded the attempt, and a failure changes
    nothing else. Only the exception's class name is stored: database errors carry
    SQL and parameter values in their messages.
    """
    fetch_log_repository.finish(
        db,
        log_id=log_id,
        status=FetchStatus.FAILED,
        http_status_code=progress.http_status_code,
        articles_found=progress.articles_found,
        articles_added=0,  # T2 was rolled back
        error_message=f"processing_error: {type(error).__name__}",
    )
    db.commit()


def ingest_source(
    db: Session, *, source: IngestionSource, fetch: FeedFetcher = fetch_feed
) -> IngestionResult:
    """Run one ingestion attempt for ``source`` and commit its outcome.

    ``db`` should be a session of its own with no pending work, since this
    function commits and rolls back. ``source`` is a snapshot, so no ORM object
    is read between transactions.

    Returns the recorded outcome, including expected failures. Any unexpected
    exception is re-raised after the attempt has been marked FAILED. If marking
    it also fails, the original exception is still the one raised: a note on it
    names the second failure, and the log may remain RUNNING.
    """
    log_id = _start_attempt(db, source=source)
    progress = _Progress()
    try:
        fetched = fetch(
            source.feed_url, etag=source.etag, last_modified=source.last_modified
        )
        progress.http_status_code = fetched.status_code
        result = _process(
            db, source=source, log_id=log_id, fetched=fetched, progress=progress
        )
        db.commit()
    except Exception as error:
        try:
            db.rollback()
            _record_failure(db, log_id=log_id, progress=progress, error=error)
        except Exception as secondary:  # noqa: BLE001 - `error` is raised below
            error.add_note(
                f"Recording the failure of fetch log {log_id} also failed "
                f"({type(secondary).__name__}); the log may remain RUNNING."
            )
            with contextlib.suppress(Exception):
                db.rollback()
            raise error  # the original; `secondary` stays attached as context
        raise
    return result
