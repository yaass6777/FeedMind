"""Source fetch logs (``source_fetch_logs``): one row per ingestion attempt.

Database operations only: insert, update and flush. Never commits or rolls back.
The ingestion service commits the RUNNING row before it starts fetching, so an
attempt that crashes is still on record, and commits again after ``finish``.

Timestamps come from the database clock only (``clock_timestamp()``, the actual
current time, not the transaction's start time), for both ``started_at`` and
``completed_at``. The application clock is never involved, so it cannot disagree
with the table's ``completed_at >= started_at`` CHECK.
"""

from sqlalchemy import func, insert, update
from sqlalchemy.orm import Session

from app.models.enums import FetchStatus
from app.models.source_fetch_log import SourceFetchLog


def create_running(db: Session, *, source_id: int) -> SourceFetchLog:
    """Insert a RUNNING log for the source (0 found, 0 added) and flush.

    A missing source is a foreign-key error and raises.
    """
    statement = (
        insert(SourceFetchLog)
        .values(
            source_id=source_id,
            status=FetchStatus.RUNNING,
            started_at=func.clock_timestamp(),
        )
        .returning(SourceFetchLog)
    )
    return db.scalars(statement).one()


def finish(
    db: Session,
    *,
    log_id: int,
    status: FetchStatus,
    articles_found: int,
    articles_added: int,
    http_status_code: int | None = None,
    error_message: str | None = None,
) -> bool:
    """Complete a RUNNING log with its final outcome.

    ``status`` must be SUCCESS, PARTIAL or FAILED (``ValueError`` for RUNNING: a
    finished log is never RUNNING). Only a log that is still RUNNING is updated, in
    one ``UPDATE``, so a log is finished at most once. Returns True if it was, and
    False if the log does not exist or was already finished (left unchanged).
    Negative counts violate the table's CHECK constraints and raise.
    """
    if status is FetchStatus.RUNNING:
        raise ValueError("a finished fetch log cannot have status RUNNING")
    result = db.execute(
        update(SourceFetchLog)
        .where(
            SourceFetchLog.id == log_id, SourceFetchLog.status == FetchStatus.RUNNING
        )
        .values(
            status=status,
            http_status_code=http_status_code,
            articles_found=articles_found,
            articles_added=articles_added,
            error_message=error_message,
            completed_at=func.clock_timestamp(),
        )
        .execution_options(synchronize_session="fetch")
    )
    return result.rowcount > 0
