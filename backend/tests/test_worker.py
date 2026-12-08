"""The ingestion worker: scheduler setup, the scheduled job, logging and lifecycle.

No database and no network. ``ingest_all_sources`` is replaced in every test that
runs the job, the session factory refuses to be called, and the autouse
``no_network`` fixture makes any real DNS lookup or HTTP request fail the test.
Tests that start a real APScheduler always shut it down.
"""

import logging
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from apscheduler.events import (
    EVENT_JOB_ERROR,
    EVENT_JOB_EXECUTED,
    EVENT_JOB_MAX_INSTANCES,
    JobExecutionEvent,
    SchedulerEvent,
)
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy.exc import IntegrityError, OperationalError

from app import worker
from app.core.config import Settings
from app.ingestion import fetcher
from app.ingestion.fetcher import fetch_feed
from app.models.enums import FetchStatus
from app.services import ingestion_run
from app.services.ingestion import IngestionResult
from app.services.ingestion_run import IngestionRunSummary, SourceIngestionError

BACKEND_DIR = Path(__file__).resolve().parents[1]
WAIT = 10.0  # generous upper bound for anything a test waits on


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("a test tried to use the network")

    monkeypatch.setattr(fetcher, "system_resolver", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)


@pytest.fixture
def caplog_info(caplog: pytest.LogCaptureFixture) -> pytest.LogCaptureFixture:
    caplog.set_level(logging.INFO, logger="app.worker")
    return caplog


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "secret_key": "w" * 40,
        "database_url": "postgresql+psycopg://user:pass@db.invalid:5432/feedmind",
        "cors_origins": "http://localhost:5173",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def no_sessions() -> Any:
    raise AssertionError("the worker tests must never open a database session")


def fake_fetch(*args: object, **kwargs: object) -> Any:
    raise AssertionError("the worker tests must never fetch")


def result(source_id: int, status: FetchStatus) -> IngestionResult:
    return IngestionResult(source_id, 100 + source_id, status, 200, 0, 0, None)


def summary_of(*items: IngestionResult | SourceIngestionError) -> IngestionRunSummary:
    return IngestionRunSummary(
        sources_selected=len(items),
        results=tuple(i for i in items if isinstance(i, IngestionResult)),
        errors=tuple(i for i in items if isinstance(i, SourceIngestionError)),
    )


def raised(error: BaseException) -> BaseException:
    """``error`` with a traceback, as it would be after being raised."""
    try:
        raise error
    except BaseException as caught:  # noqa: BLE001 - returned to the caller
        return caught


@dataclass
class FakeRun:
    """Stands in for ``ingest_all_sources``: records calls, returns or raises."""

    outcome: IngestionRunSummary | BaseException = field(
        default_factory=lambda: summary_of()
    )
    calls: list[tuple[Any, Any]] = field(default_factory=list)
    started: threading.Event = field(default_factory=threading.Event)
    release: threading.Event | None = None  # if set, each run waits for it

    def __call__(self, session_factory: Any, *, fetch: Any) -> IngestionRunSummary:
        self.calls.append((session_factory, fetch))
        self.started.set()
        if self.release is not None:
            assert self.release.wait(WAIT), "the test never released the run"
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


@pytest.fixture
def fake_run(monkeypatch: pytest.MonkeyPatch) -> FakeRun:
    fake = FakeRun()
    monkeypatch.setattr(ingestion_run, "ingest_all_sources", fake)
    return fake


@pytest.fixture
def schedulers() -> Iterator[list[BackgroundScheduler]]:
    """Real schedulers created by a test; any still running are shut down."""
    created: list[BackgroundScheduler] = []
    yield created
    for scheduler in created:
        if scheduler.running:
            scheduler.shutdown(wait=True)


def real_scheduler(
    schedulers: list[BackgroundScheduler], **settings: Any
) -> BackgroundScheduler:
    scheduler = worker.create_scheduler(
        make_settings(**settings), no_sessions, fetch=fake_fetch
    )
    schedulers.append(scheduler)
    return scheduler


class EventLog:
    """Collects scheduler events so a test can wait for them."""

    def __init__(self, scheduler: BackgroundScheduler, mask: int) -> None:
        self.events: list[SchedulerEvent] = []
        self._condition = threading.Condition()
        scheduler.add_listener(self._record, mask)

    def _record(self, event: SchedulerEvent) -> None:
        with self._condition:
            self.events.append(event)
            self._condition.notify_all()

    def wait_for(self, count: int) -> list[SchedulerEvent]:
        with self._condition:
            assert self._condition.wait_for(lambda: len(self.events) >= count, WAIT)
            return list(self.events)


def run_now(scheduler: BackgroundScheduler) -> None:
    scheduler.modify_job(worker.INGESTION_JOB_ID, next_run_time=datetime.now(UTC))


# --- Scheduler configuration ----------------------------------------------------------------


def test_one_ingestion_job_is_registered() -> None:
    scheduler = worker.create_scheduler(make_settings(), no_sessions, fetch=fake_fetch)

    (job,) = scheduler.get_jobs()
    assert job.id == worker.INGESTION_JOB_ID
    assert job.name == "RSS ingestion"
    assert job.func is worker.run_ingestion
    assert job.args == ()
    assert job.kwargs == {"session_factory": no_sessions, "fetch": fake_fetch}
    assert job.kwargs["session_factory"] is no_sessions
    assert job.kwargs["fetch"] is fake_fetch
    assert scheduler.running is False  # created, not started


def test_the_real_fetcher_is_the_default() -> None:
    scheduler = worker.create_scheduler(make_settings(), no_sessions)

    assert scheduler.get_job(worker.INGESTION_JOB_ID).kwargs["fetch"] is fetch_feed


def test_the_default_interval_is_sixty_minutes() -> None:
    job = worker.create_scheduler(make_settings(), no_sessions).get_job(
        worker.INGESTION_JOB_ID
    )

    assert isinstance(job.trigger, IntervalTrigger)
    assert job.trigger.interval == timedelta(minutes=60)


@pytest.mark.parametrize("minutes", [5, 15, 240, 1440])
def test_the_interval_comes_from_settings(minutes: int) -> None:
    job = worker.create_scheduler(
        make_settings(ingestion_interval_minutes=minutes), no_sessions
    ).get_job(worker.INGESTION_JOB_ID)

    assert job.trigger.interval == timedelta(minutes=minutes)
    assert job.misfire_grace_time == minutes * 60 // 2


def test_runs_never_overlap_and_missed_runs_coalesce() -> None:
    job = worker.create_scheduler(make_settings(), no_sessions).get_job(
        worker.INGESTION_JOB_ID
    )

    assert job.max_instances == 1
    assert job.coalesce is True
    assert job.misfire_grace_time == 30 * 60  # half of the 60-minute interval


@pytest.mark.parametrize(("minutes", "grace"), [(5, 150), (60, 1800), (1440, 43_200)])
def test_misfire_grace_is_half_the_interval(minutes: int, grace: int) -> None:
    assert worker.misfire_grace_seconds(minutes) == grace


def test_the_scheduler_and_trigger_use_utc() -> None:
    scheduler = worker.create_scheduler(make_settings(), no_sessions)

    assert scheduler.timezone is UTC
    assert scheduler.get_job(worker.INGESTION_JOB_ID).trigger.timezone is UTC


def test_the_first_run_is_one_interval_after_startup(
    schedulers: list[BackgroundScheduler], fake_run: FakeRun
) -> None:
    # The interval trigger fixes its first run time when create_scheduler() builds
    # it, so the lower bound is taken before the scheduler is created.
    before = datetime.now(UTC)
    scheduler = real_scheduler(schedulers, ingestion_interval_minutes=15)

    scheduler.start(paused=True)  # computes run times without running anything

    next_run = scheduler.get_job(worker.INGESTION_JOB_ID).next_run_time
    assert next_run.utcoffset() == timedelta(0)
    assert before + timedelta(minutes=15) <= next_run
    assert next_run <= datetime.now(UTC) + timedelta(minutes=15)
    assert fake_run.calls == []  # no immediate run at startup


# --- Scheduler behaviour (real APScheduler, job triggered on demand) ------------------------


def test_the_scheduled_job_calls_ingest_all_sources(
    schedulers: list[BackgroundScheduler], fake_run: FakeRun
) -> None:
    scheduler = real_scheduler(schedulers)
    executed = EventLog(scheduler, EVENT_JOB_EXECUTED | EVENT_JOB_ERROR)
    scheduler.start()

    run_now(scheduler)

    (event,) = executed.wait_for(1)
    assert event.code == EVENT_JOB_EXECUTED
    assert fake_run.calls == [(no_sessions, fake_fetch)]


def test_a_failing_run_does_not_stop_the_scheduler(
    schedulers: list[BackgroundScheduler], fake_run: FakeRun
) -> None:
    fake_run.outcome = RuntimeError("database unavailable")
    scheduler = real_scheduler(schedulers)
    executed = EventLog(scheduler, EVENT_JOB_EXECUTED | EVENT_JOB_ERROR)
    scheduler.start()

    run_now(scheduler)
    executed.wait_for(1)
    run_now(scheduler)
    events = executed.wait_for(2)

    # The job handled the failure itself: APScheduler saw two clean executions.
    assert [event.code for event in events] == [EVENT_JOB_EXECUTED] * 2
    assert len(fake_run.calls) == 2
    assert scheduler.running is True
    assert scheduler.get_job(worker.INGESTION_JOB_ID) is not None


def test_a_run_due_while_one_is_running_is_skipped(
    schedulers: list[BackgroundScheduler], fake_run: FakeRun
) -> None:
    fake_run.release = threading.Event()
    scheduler = real_scheduler(schedulers)
    skipped = EventLog(scheduler, EVENT_JOB_MAX_INSTANCES)
    executed = EventLog(scheduler, EVENT_JOB_EXECUTED | EVENT_JOB_ERROR)
    scheduler.start()

    run_now(scheduler)
    assert fake_run.started.wait(WAIT)
    run_now(scheduler)  # due again while the first run is still going
    skipped.wait_for(1)
    fake_run.release.set()
    executed.wait_for(1)

    assert len(fake_run.calls) == 1


# --- The job: run_ingestion -----------------------------------------------------------------


def test_run_ingestion_passes_its_arguments_through(fake_run: FakeRun) -> None:
    fake_run.outcome = expected = summary_of(result(1, FetchStatus.SUCCESS))

    returned = worker.run_ingestion(no_sessions, fetch=fake_fetch)

    assert returned is expected
    assert fake_run.calls == [(no_sessions, fake_fetch)]
    assert fake_run.calls[0][0] is no_sessions
    assert fake_run.calls[0][1] is fake_fetch


def test_run_ingestion_uses_the_real_fetcher_by_default(fake_run: FakeRun) -> None:
    worker.run_ingestion(no_sessions)

    assert fake_run.calls[0][1] is fetch_feed


def test_a_completed_run_logs_its_summary(
    fake_run: FakeRun, caplog_info: pytest.LogCaptureFixture
) -> None:
    fake_run.outcome = summary_of(
        result(1, FetchStatus.SUCCESS),
        result(2, FetchStatus.SUCCESS),
        result(3, FetchStatus.PARTIAL),
        result(4, FetchStatus.FAILED),
        result(5, FetchStatus.FAILED),
        result(6, FetchStatus.FAILED),
        SourceIngestionError(7, raised(ValueError("unexpected"))),
    )

    worker.run_ingestion(no_sessions, fetch=fake_fetch)

    messages = [record.getMessage() for record in caplog_info.records]
    assert messages[0] == "Ingestion run started"
    assert messages[1] == (
        "Ingestion run finished: 7 sources selected, 7 processed, "
        "2 succeeded, 1 partial, 3 failed, 1 unexpected errors"
    )
    assert caplog_info.records[1].levelno == logging.INFO


def test_an_empty_run_logs_zero_counts(
    fake_run: FakeRun, caplog_info: pytest.LogCaptureFixture
) -> None:
    worker.run_ingestion(no_sessions, fetch=fake_fetch)

    assert caplog_info.records[-1].getMessage() == (
        "Ingestion run finished: 0 sources selected, 0 processed, "
        "0 succeeded, 0 partial, 0 failed, 0 unexpected errors"
    )


def test_each_unexpected_error_is_logged_with_source_id_and_traceback(
    fake_run: FakeRun, caplog_info: pytest.LogCaptureFixture
) -> None:
    first = raised(RuntimeError("first problem"))
    second = raised(LookupError("second problem"))
    fake_run.outcome = summary_of(
        SourceIngestionError(7, first), SourceIngestionError(9, second)
    )

    worker.run_ingestion(no_sessions, fetch=fake_fetch)

    errors = [r for r in caplog_info.records if r.levelno == logging.ERROR]
    assert [r.getMessage() for r in errors] == [
        "Unexpected error while ingesting source 7",
        "Unexpected error while ingesting source 9",
    ]
    assert errors[0].exc_info[1] is first
    assert errors[1].exc_info[1] is second
    assert "Traceback (most recent call last)" in caplog_info.text
    assert "RuntimeError: first problem" in caplog_info.text
    assert "LookupError: second problem" in caplog_info.text


def test_a_run_that_cannot_start_is_logged_and_not_raised(
    fake_run: FakeRun, caplog_info: pytest.LogCaptureFixture
) -> None:
    fake_run.outcome = error = raised(ConnectionError("cannot list sources"))

    returned = worker.run_ingestion(no_sessions, fetch=fake_fetch)

    assert returned is None
    record = caplog_info.records[-1]
    assert record.levelno == logging.ERROR
    assert record.getMessage() == "Ingestion run failed before processing any source"
    assert record.exc_info[1] is error
    assert "Ingestion run finished" not in caplog_info.text


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt, SystemExit])
def test_interrupts_are_not_swallowed_by_the_job(
    fake_run: FakeRun, interrupt: type[BaseException]
) -> None:
    fake_run.outcome = interrupt()

    with pytest.raises(interrupt):
        worker.run_ingestion(no_sessions, fetch=fake_fetch)


def database_error(secret: str) -> IntegrityError:
    return IntegrityError(
        "INSERT INTO articles (title) VALUES (%(title)s)",
        {"title": secret},
        Exception("duplicate key value violates unique constraint"),
    )


def test_sql_parameters_are_not_logged_for_source_errors(
    fake_run: FakeRun, caplog_info: pytest.LogCaptureFixture
) -> None:
    fake_run.outcome = summary_of(
        SourceIngestionError(3, raised(database_error("secret-title")))
    )

    worker.run_ingestion(no_sessions, fetch=fake_fetch)

    assert "secret-title" not in caplog_info.text
    assert "SQL parameters hidden" in caplog_info.text
    assert "INSERT INTO articles" in caplog_info.text  # the statement shape stays
    assert "Unexpected error while ingesting source 3" in caplog_info.text


def test_sql_parameters_are_not_logged_in_a_chained_error(
    fake_run: FakeRun, caplog_info: pytest.LogCaptureFixture
) -> None:
    secret = "chained-" + "secret"  # not a literal: tracebacks show source lines
    try:
        try:
            raise database_error(secret)
        except IntegrityError as inner:
            raise RuntimeError("wrapper") from inner
    except RuntimeError as outer:
        fake_run.outcome = summary_of(SourceIngestionError(4, outer))

    worker.run_ingestion(no_sessions, fetch=fake_fetch)

    assert secret not in caplog_info.text
    assert "SQL parameters hidden" in caplog_info.text
    assert "RuntimeError: wrapper" in caplog_info.text


def test_sql_parameters_are_not_logged_when_the_run_fails(
    fake_run: FakeRun, caplog_info: pytest.LogCaptureFixture
) -> None:
    fake_run.outcome = raised(
        OperationalError("SELECT 1 WHERE id = %(id)s", {"id": "run-secret"}, None)
    )

    worker.run_ingestion(no_sessions, fetch=fake_fetch)

    assert "run-secret" not in caplog_info.text
    assert "SQL parameters hidden" in caplog_info.text


def test_logging_uses_utc_timestamps(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}
    monkeypatch.setattr(logging, "basicConfig", lambda **kw: captured.update(kw))

    worker.configure_logging()

    (handler,) = captured["handlers"]
    assert captured["level"] == logging.INFO
    assert handler.formatter.converter is time.gmtime
    assert handler.formatter.datefmt.endswith("Z")


# --- Lifecycle: run_worker ------------------------------------------------------------------


@dataclass
class FakeJob:
    trigger: IntervalTrigger = field(
        default_factory=lambda: IntervalTrigger(minutes=60, timezone=UTC)
    )
    next_run_time: datetime = datetime(2026, 12, 7, 13, 0, tzinfo=UTC)


class FakeScheduler:
    """Enough of a scheduler for run_worker; ``on_start`` runs inside start()."""

    def __init__(self, events: list[str], on_start: Any = None) -> None:
        self.events = events
        self.on_start = on_start
        self.running = False

    def start(self) -> None:
        self.events.append("start")
        self.running = True
        if self.on_start is not None:
            self.on_start()

    def get_job(self, job_id: str) -> FakeJob:
        assert job_id == worker.INGESTION_JOB_ID
        return FakeJob()

    def shutdown(self, wait: bool = True) -> None:
        self.events.append(f"shutdown(wait={wait})")
        self.running = False


@dataclass
class FakeEngine:
    events: list[str]

    def dispose(self) -> None:
        self.events.append("dispose")


@pytest.fixture
def original_handlers() -> Iterator[dict[signal.Signals, Any]]:
    before = {sig: signal.getsignal(sig) for sig in worker.SHUTDOWN_SIGNALS}
    yield before
    for sig, handler in before.items():  # never leave the test session changed
        signal.signal(sig, handler)


def test_worker_starts_and_shuts_down_cleanly(
    original_handlers: dict[signal.Signals, Any],
    caplog_info: pytest.LogCaptureFixture,
) -> None:
    events: list[str] = []
    stop = threading.Event()
    stop.set()

    worker.run_worker(FakeScheduler(events), engine=FakeEngine(events), stop=stop)

    assert events == ["start", "shutdown(wait=True)", "dispose"]
    messages = [r.getMessage() for r in caplog_info.records]
    assert messages[0] == (
        "Ingestion worker started: every 60 minutes, "
        "first run at 2026-12-07T13:00:00+00:00"
    )
    assert messages[-1] == "Ingestion worker stopped"
    assert {s: signal.getsignal(s) for s in original_handlers} == original_handlers


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
def test_a_shutdown_signal_stops_the_worker(
    original_handlers: dict[signal.Signals, Any],
    caplog_info: pytest.LogCaptureFixture,
    sig: signal.Signals,
) -> None:
    events: list[str] = []

    def send_signal() -> None:
        assert signal.getsignal(sig) not in (original_handlers[sig], None)
        signal.raise_signal(sig)

    worker.run_worker(
        FakeScheduler(events, on_start=send_signal), engine=FakeEngine(events)
    )

    assert events == ["start", "shutdown(wait=True)", "dispose"]
    assert f"Received {sig.name}, shutting down" in caplog_info.text
    assert {s: signal.getsignal(s) for s in original_handlers} == original_handlers


def test_a_repeated_signal_is_harmless(
    original_handlers: dict[signal.Signals, Any],
    caplog_info: pytest.LogCaptureFixture,
) -> None:
    events: list[str] = []

    def send_twice() -> None:
        signal.raise_signal(signal.SIGTERM)
        signal.raise_signal(signal.SIGINT)

    worker.run_worker(
        FakeScheduler(events, on_start=send_twice), engine=FakeEngine(events)
    )

    assert events == ["start", "shutdown(wait=True)", "dispose"]
    assert caplog_info.text.count("shutting down") == 1


def test_resources_are_released_if_startup_fails(
    original_handlers: dict[signal.Signals, Any],
) -> None:
    events: list[str] = []

    class NotStarting(FakeScheduler):
        def start(self) -> None:
            self.events.append("start")
            raise RuntimeError("scheduler could not start")

    with pytest.raises(RuntimeError, match="could not start"):
        worker.run_worker(NotStarting(events), engine=FakeEngine(events))

    assert events == ["start", "dispose"]  # nothing to shut down
    assert {s: signal.getsignal(s) for s in original_handlers} == original_handlers


class FailingShutdown(FakeScheduler):
    def __init__(self, events: list[str], error: Exception) -> None:
        super().__init__(events)
        self.error = error

    def shutdown(self, wait: bool = True) -> None:
        self.events.append(f"shutdown(wait={wait})")
        raise self.error


@dataclass
class FailingEngine(FakeEngine):
    error: Exception = field(default_factory=lambda: RuntimeError("dispose failed"))

    def dispose(self) -> None:
        self.events.append("dispose")
        raise self.error


def stopped() -> threading.Event:
    stop = threading.Event()
    stop.set()
    return stop


def test_a_failing_scheduler_shutdown_still_disposes_and_restores(
    original_handlers: dict[signal.Signals, Any],
    caplog_info: pytest.LogCaptureFixture,
) -> None:
    events: list[str] = []
    error = RuntimeError("shutdown failed")

    with pytest.raises(RuntimeError) as caught:
        worker.run_worker(
            FailingShutdown(events, error), engine=FakeEngine(events), stop=stopped()
        )

    assert caught.value is error  # raised, not swallowed
    assert events == ["start", "shutdown(wait=True)", "dispose"]
    assert {s: signal.getsignal(s) for s in original_handlers} == original_handlers
    assert "Ingestion worker stopped" not in caplog_info.text


def test_a_failing_engine_disposal_still_restores_signal_handlers(
    original_handlers: dict[signal.Signals, Any],
    caplog_info: pytest.LogCaptureFixture,
) -> None:
    events: list[str] = []
    engine = FailingEngine(events)

    with pytest.raises(RuntimeError) as caught:
        worker.run_worker(FakeScheduler(events), engine=engine, stop=stopped())

    assert caught.value is engine.error
    assert events == ["start", "shutdown(wait=True)", "dispose"]
    assert {s: signal.getsignal(s) for s in original_handlers} == original_handlers
    assert "Ingestion worker stopped" not in caplog_info.text


def test_when_shutdown_and_disposal_both_fail_neither_error_is_lost(
    original_handlers: dict[signal.Signals, Any],
    caplog_info: pytest.LogCaptureFixture,
) -> None:
    events: list[str] = []
    shutdown_error = RuntimeError("shutdown failed")
    engine = FailingEngine(events, ConnectionError("dispose failed"))

    with pytest.raises(ConnectionError) as caught:
        worker.run_worker(
            FailingShutdown(events, shutdown_error), engine=engine, stop=stopped()
        )

    assert caught.value is engine.error
    assert caught.value.__context__ is shutdown_error  # the first failure is kept
    assert events == ["start", "shutdown(wait=True)", "dispose"]
    assert {s: signal.getsignal(s) for s in original_handlers} == original_handlers
    assert "Ingestion worker stopped" not in caplog_info.text


def test_a_clean_shutdown_is_reported_as_stopped(
    original_handlers: dict[signal.Signals, Any],
    caplog_info: pytest.LogCaptureFixture,
) -> None:
    events: list[str] = []

    worker.run_worker(FakeScheduler(events), engine=FakeEngine(events), stop=stopped())

    assert caplog_info.records[-1].getMessage() == "Ingestion worker stopped"


def test_shutdown_waits_for_a_run_in_progress(
    original_handlers: dict[signal.Signals, Any],
    schedulers: list[BackgroundScheduler],
    fake_run: FakeRun,
) -> None:
    events: list[str] = []
    fake_run.release = threading.Event()
    stop = threading.Event()
    scheduler = real_scheduler(schedulers)
    finished = EventLog(scheduler, EVENT_JOB_EXECUTED | EVENT_JOB_ERROR)
    run_now(scheduler)  # kept when the scheduler starts: the job runs at once

    def stop_during_the_run() -> None:
        assert fake_run.started.wait(WAIT)
        stop.set()  # shutdown requested while the run is still going
        time.sleep(0.2)
        events.append("run released")
        fake_run.release.set()

    helper = threading.Thread(target=stop_during_the_run)
    helper.start()
    worker.run_worker(scheduler, engine=FakeEngine(events), stop=stop)
    helper.join(WAIT)

    assert events == ["run released", "dispose"]
    (event,) = finished.wait_for(1)
    assert isinstance(event, JobExecutionEvent)
    assert event.code == EVENT_JOB_EXECUTED
    assert scheduler.running is False


# --- Entry point ----------------------------------------------------------------------------


def test_main_wires_settings_session_factory_and_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = make_settings(ingestion_interval_minutes=30)
    factory, engine = object(), object()
    calls: dict[str, Any] = {}
    monkeypatch.setattr(worker, "configure_logging", lambda: calls.update(logs=True))
    monkeypatch.setattr(worker, "get_settings", lambda: settings)
    monkeypatch.setattr(worker, "get_session_factory", lambda: factory)
    monkeypatch.setattr(worker, "get_engine", lambda: engine)

    def fake_run_worker(scheduler: BackgroundScheduler, *, engine: object) -> None:
        calls.update(scheduler=scheduler, engine=engine)

    monkeypatch.setattr(worker, "run_worker", fake_run_worker)

    worker.main()

    assert calls["logs"] is True
    assert calls["engine"] is engine
    job = calls["scheduler"].get_job(worker.INGESTION_JOB_ID)
    assert job.kwargs == {"session_factory": factory, "fetch": fetch_feed}
    assert job.trigger.interval == timedelta(minutes=30)


def run_python(*args: str, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, *args],
        cwd=BACKEND_DIR,
        env={"SYSTEMROOT": os.environ.get("SYSTEMROOT", ""), **env},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_importing_the_worker_has_no_side_effects() -> None:
    """No configuration, no scheduler thread and no logging set-up on import."""
    result = run_python(
        "-c",
        "import logging, threading, app.worker; "
        "assert not logging.getLogger().handlers; "
        "assert all(t.name != 'APScheduler' for t in threading.enumerate())",
    )

    assert result.returncode == 0, result.stderr


def test_the_module_is_executable_and_validates_its_settings() -> None:
    """``python -m app.worker`` runs main(), which loads and checks settings.

    An out-of-range interval (an environment variable wins over any .env file)
    makes it stop at the settings, before any database or network use. The error
    names the field without echoing configuration values.
    """
    result = run_python(
        "-m",
        "app.worker",
        INGESTION_INTERVAL_MINUTES="1",
        SECRET_KEY="k" * 40,
        DATABASE_URL="postgresql+psycopg://user:topsecret@db.invalid:5432/feedmind",
        CORS_ORIGINS="http://localhost:5173",
    )

    assert result.returncode != 0
    assert "ingestion_interval_minutes" in result.stderr
    assert "topsecret" not in result.stderr
    assert "k" * 40 not in result.stderr


# --- The API does not run the worker --------------------------------------------------------


def test_the_api_never_imports_or_starts_the_scheduler() -> None:
    """Building the app and running its startup leaves APScheduler untouched."""
    script = (
        "import sys, threading\n"
        "from fastapi.testclient import TestClient\n"
        "from app.core.config import Settings\n"
        "from app.main import create_app\n"
        "settings = Settings(_env_file=None, secret_key='a' * 40,\n"
        "    database_url='postgresql+psycopg://u:p@db.invalid:5432/feedmind',\n"
        "    cors_origins='http://localhost:5173')\n"
        "with TestClient(create_app(settings)) as client:\n"
        "    assert client.get('/api/v1/health').status_code == 200\n"
        "    threads = [t.name for t in threading.enumerate()]\n"
        "assert 'APScheduler' not in threads, threads\n"
        "loaded = [m for m in sys.modules if m.startswith(('apscheduler', 'app.worker'))]\n"
        "assert not loaded, loaded\n"
        "print('ok')\n"
    )

    result = run_python("-c", script)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"
