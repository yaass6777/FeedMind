"""FeedMind RSS ingestion worker: ``python -m app.worker`` (from ``backend/``).

A process of its own, separate from the API: FastAPI never imports or starts it.
It shares the backend code and the PostgreSQL database through the application's
settings, engine and session factory, and runs ``ingest_all_sources`` on a
schedule. All ingestion logic stays in the services.

Scheduling (APScheduler 3.x, everything in UTC):

- One interval job, every ``INGESTION_INTERVAL_MINUTES`` (provisional default 60).
  The first run is one interval after startup; there is no extra run at startup.
- ``max_instances=1`` and a single executor thread: runs never overlap. A run
  that is due while the previous one is still going is skipped (APScheduler
  logs a warning) rather than queued.
- ``coalesce=True``: runs missed while the worker was stalled collapse into one.
- ``misfire_grace_time`` is half the interval: a run that is later than that is
  skipped, because the next one is closer.

Shutdown: SIGINT (Ctrl+C) or SIGTERM stops the scheduler, so no new run starts.
A run already in progress is allowed to finish (interrupting it would leave its
fetch log RUNNING); then the database engine is disposed.
"""

import logging
import signal
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC
from types import FrameType
from typing import Any, Final

from apscheduler.executors.pool import ThreadPoolExecutor
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import Engine
from sqlalchemy.exc import StatementError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.session import get_engine, get_session_factory
from app.ingestion.fetcher import fetch_feed
from app.services import ingestion_run
from app.services.ingestion import FeedFetcher
from app.services.ingestion_run import IngestionRunSummary

logger = logging.getLogger("app.worker")

INGESTION_JOB_ID: Final = "rss_ingestion"
SHUTDOWN_SIGNALS: Final = (signal.SIGINT, signal.SIGTERM)
# How often the main thread checks for a shutdown request. Waiting in short
# slices keeps the process responsive to signals on every platform.
STOP_POLL_SECONDS: Final = 1.0

LOG_FORMAT: Final = "%(asctime)s %(levelname)s %(name)s: %(message)s"
LOG_DATE_FORMAT: Final = "%Y-%m-%dT%H:%M:%SZ"


# --- Logging ------------------------------------------------------------------------------


def configure_logging(level: int = logging.INFO) -> None:
    """Log to stderr with UTC timestamps (only if logging is not set up yet)."""
    handler = logging.StreamHandler()
    formatter = logging.Formatter(LOG_FORMAT, LOG_DATE_FORMAT)
    formatter.converter = time.gmtime
    handler.setFormatter(formatter)
    logging.basicConfig(level=level, handlers=[handler])


def _exception_chain(error: BaseException) -> Iterator[BaseException]:
    seen: set[int] = set()
    pending: list[BaseException | None] = [error]
    while pending:
        current = pending.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        pending.extend((current.__cause__, current.__context__))


def _hide_sql_parameters(error: BaseException) -> None:
    """Keep SQL parameter values (article data, user input) out of the log.

    SQLAlchemy prints a failed statement's parameters in the exception message;
    with ``hide_parameters`` set it prints a placeholder instead. The SQL text and
    the database's own message are still shown.
    """
    for current in _exception_chain(error):
        if isinstance(current, StatementError):
            current.hide_parameters = True


def log_summary(summary: IngestionRunSummary) -> None:
    """Log a finished run: the counts, then each unexpected per-source error."""
    logger.info(
        "Ingestion run finished: %d sources selected, %d processed, "
        "%d succeeded, %d partial, %d failed, %d unexpected errors",
        summary.sources_selected,
        summary.processed,
        summary.succeeded,
        summary.partial,
        summary.failed,
        summary.error_count,
    )
    for item in summary.errors:
        _hide_sql_parameters(item.error)
        logger.error(
            "Unexpected error while ingesting source %d",
            item.source_id,
            exc_info=item.error,
        )


# --- The scheduled job --------------------------------------------------------------------


def run_ingestion(
    session_factory: Callable[[], Session],
    *,
    fetch: FeedFetcher = fetch_feed,
) -> IngestionRunSummary | None:
    """The scheduled job: one ingestion run, logged. Never raises an ``Exception``.

    Returns the summary, or None if the run could not start (the active sources
    could not be listed). A failure is logged and the worker waits for the next
    scheduled run.
    """
    logger.info("Ingestion run started")
    try:
        summary = ingestion_run.ingest_all_sources(session_factory, fetch=fetch)
    except Exception as error:
        _hide_sql_parameters(error)
        logger.exception("Ingestion run failed before processing any source")
        return None
    log_summary(summary)
    return summary


# --- Scheduler ----------------------------------------------------------------------------


def misfire_grace_seconds(interval_minutes: int) -> int:
    """How late a run may start: half the interval (the next run is then closer)."""
    return interval_minutes * 60 // 2


def create_scheduler(
    settings: Settings,
    session_factory: Callable[[], Session],
    *,
    fetch: FeedFetcher = fetch_feed,
) -> BackgroundScheduler:
    """A UTC scheduler with the ingestion job registered (not started)."""
    interval = settings.ingestion_interval_minutes
    scheduler = BackgroundScheduler(
        timezone=UTC,
        executors={"default": ThreadPoolExecutor(max_workers=1)},
    )
    scheduler.add_job(
        run_ingestion,
        trigger=IntervalTrigger(minutes=interval, timezone=UTC),
        id=INGESTION_JOB_ID,
        name="RSS ingestion",
        kwargs={"session_factory": session_factory, "fetch": fetch},
        max_instances=1,
        coalesce=True,
        misfire_grace_time=misfire_grace_seconds(interval),
        replace_existing=True,
    )
    return scheduler


# --- Process lifecycle --------------------------------------------------------------------


def _install_signal_handlers(stop: threading.Event) -> dict[signal.Signals, Any]:
    def request_stop(signum: int, frame: FrameType | None) -> None:
        if not stop.is_set():
            logger.info("Received %s, shutting down", signal.Signals(signum).name)
        stop.set()

    return {sig: signal.signal(sig, request_stop) for sig in SHUTDOWN_SIGNALS}


def _restore_signal_handlers(previous: dict[signal.Signals, Any]) -> None:
    for sig, handler in previous.items():
        signal.signal(sig, handler)


def run_worker(
    scheduler: BackgroundScheduler,
    *,
    engine: Engine,
    stop: threading.Event | None = None,
) -> None:
    """Run ``scheduler`` until SIGINT/SIGTERM (or ``stop`` is set), then clean up.

    Must be called from the main thread (signal handlers can only be installed
    there). On the way out, whatever happened: the scheduler is shut down,
    waiting for a run in progress to finish, the engine's connections are closed
    and the previous signal handlers are restored.

    Each cleanup step runs even if an earlier one raised. A cleanup failure is
    raised, never swallowed (an earlier failure stays attached as its
    ``__context__``), and the worker is then not reported as cleanly stopped.
    """
    stop = stop if stop is not None else threading.Event()
    previous = _install_signal_handlers(stop)
    try:
        scheduler.start()
        job = scheduler.get_job(INGESTION_JOB_ID)
        logger.info(
            "Ingestion worker started: every %d minutes, first run at %s",
            job.trigger.interval.total_seconds() // 60,
            job.next_run_time.isoformat(),
        )
        while not stop.wait(STOP_POLL_SECONDS):
            pass
    finally:
        try:
            try:
                if scheduler.running:
                    logger.info(
                        "Stopping the scheduler; a run in progress will finish first"
                    )
                    scheduler.shutdown(wait=True)
            finally:
                engine.dispose()
        finally:
            _restore_signal_handlers(previous)
        logger.info("Ingestion worker stopped")  # reached only if cleanup succeeded


def main() -> None:
    """Entry point for ``python -m app.worker``."""
    configure_logging()
    settings = get_settings()
    scheduler = create_scheduler(settings, get_session_factory())
    run_worker(scheduler, engine=get_engine())


if __name__ == "__main__":
    main()
