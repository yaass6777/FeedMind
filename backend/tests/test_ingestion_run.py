"""Multi-source orchestration with fake sessions: no database and no network.

``list_active_for_ingestion`` and ``ingest_source`` are replaced, so these tests
cover only what the orchestrator itself decides: order, session lifecycle,
failure isolation and the summary. The real end-to-end run is covered by
``test_postgres_ingestion_run.py``.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Self

import pytest

from app.ingestion.fetcher import fetch_feed
from app.models.enums import FetchStatus
from app.repositories import source as source_repository
from app.repositories.source import IngestionSource
from app.services import ingestion as ingestion_service
from app.services.ingestion import IngestionResult
from app.services.ingestion_run import (
    IngestionRunSummary,
    SourceIngestionError,
    ingest_all_sources,
)


@dataclass(eq=False)
class FakeSession:
    """Enough of a ``Session`` for the orchestrator: context manager and close."""

    number: int
    events: list[str]
    closed: bool = False

    def __enter__(self) -> Self:
        self.events.append(f"open {self.number}")
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()  # like Session.__exit__

    def close(self) -> None:
        self.closed = True
        self.events.append(f"close {self.number}")


@dataclass
class FakeFactory:
    events: list[str] = field(default_factory=list)
    sessions: list[FakeSession] = field(default_factory=list)

    def __call__(self) -> FakeSession:
        session = FakeSession(len(self.sessions), self.events)
        self.sessions.append(session)
        return session


def source(source_id: int) -> IngestionSource:
    return IngestionSource(
        id=source_id,
        name=f"Source {source_id}",
        feed_url=f"https://feeds.example.com/{source_id}/rss",
        category_id=1,
        etag=None,
        last_modified=None,
    )


def result(source_id: int, status: FetchStatus) -> IngestionResult:
    return IngestionResult(
        source_id=source_id,
        log_id=1000 + source_id,
        status=status,
        http_status_code=200,
        articles_found=0,
        articles_added=0,
        error_message=None,
    )


@dataclass
class Call:
    source_id: int
    session: FakeSession
    fetch: Any


class FakeIngestion:
    """Stands in for ``ingest_source``: returns a status or raises, per source."""

    def __init__(self, factory: FakeFactory) -> None:
        self.factory = factory
        self.outcomes: dict[int, FetchStatus | BaseException] = {}
        self.calls: list[Call] = []

    def __call__(
        self, db: FakeSession, *, source: IngestionSource, fetch: Any
    ) -> IngestionResult:
        # The source's own session is open; every earlier session is closed.
        assert db.closed is False
        assert all(s.closed for s in self.factory.sessions if s is not db)
        self.calls.append(Call(source.id, db, fetch))
        self.factory.events.append(f"ingest {source.id}")
        outcome = self.outcomes.get(source.id, FetchStatus.SUCCESS)
        if isinstance(outcome, BaseException):
            raise outcome
        return result(source.id, outcome)

    @property
    def order(self) -> list[int]:
        return [call.source_id for call in self.calls]


@pytest.fixture
def factory() -> FakeFactory:
    return FakeFactory()


@pytest.fixture
def listed(
    monkeypatch: pytest.MonkeyPatch, factory: FakeFactory
) -> list[IngestionSource | BaseException]:
    """What the listing query returns; an exception in it is raised instead."""
    returned: list[IngestionSource | BaseException] = []

    def list_active_for_ingestion(db: FakeSession) -> list[IngestionSource]:
        assert db.closed is False
        factory.events.append("list")
        for value in returned:
            if isinstance(value, BaseException):
                raise value
        return list(returned)  # type: ignore[arg-type]

    monkeypatch.setattr(
        source_repository, "list_active_for_ingestion", list_active_for_ingestion
    )
    return returned


@pytest.fixture
def ingest(monkeypatch: pytest.MonkeyPatch, factory: FakeFactory) -> FakeIngestion:
    fake = FakeIngestion(factory)
    monkeypatch.setattr(ingestion_service, "ingest_source", fake)
    return fake


def run(factory: FakeFactory, fetch: Callable[..., Any] = fetch_feed):
    return ingest_all_sources(factory, fetch=fetch)  # type: ignore[arg-type]


def with_sources(
    listed: list[IngestionSource | BaseException], *ids: int
) -> list[IngestionSource]:
    sources = [source(source_id) for source_id in ids]
    listed.extend(sources)
    return sources


# --- Selection and order --------------------------------------------------------------------


def test_no_active_sources_gives_an_empty_summary(
    factory: FakeFactory, listed: list, ingest: FakeIngestion
) -> None:
    summary = run(factory)

    assert summary == IngestionRunSummary(sources_selected=0, results=(), errors=())
    assert (
        summary.processed,
        summary.succeeded,
        summary.partial,
        summary.failed,
        summary.error_count,
    ) == (0, 0, 0, 0, 0)
    assert ingest.calls == []
    assert factory.events == ["open 0", "list", "close 0"]  # only the listing session


def test_sources_are_processed_in_snapshot_order(
    factory: FakeFactory, listed: list, ingest: FakeIngestion
) -> None:
    # The repository orders by id; the orchestrator keeps whatever order it gets.
    with_sources(listed, 3, 1, 2)

    summary = run(factory)

    assert ingest.order == [3, 1, 2]
    assert [r.source_id for r in summary.results] == [3, 1, 2]
    assert summary.sources_selected == 3


def test_sources_are_processed_one_at_a_time_after_the_listing_session_closes(
    factory: FakeFactory, listed: list, ingest: FakeIngestion
) -> None:
    with_sources(listed, 1, 2)

    run(factory)

    assert factory.events == [
        "open 0",
        "list",
        "close 0",
        "open 1",
        "ingest 1",
        "close 1",
        "open 2",
        "ingest 2",
        "close 2",
    ]


# --- Sessions -------------------------------------------------------------------------------


def test_the_listing_session_is_not_used_for_any_source(
    factory: FakeFactory, listed: list, ingest: FakeIngestion
) -> None:
    with_sources(listed, 1, 2, 3)

    run(factory)

    listing = factory.sessions[0]
    assert all(call.session is not listing for call in ingest.calls)


def test_every_source_gets_a_fresh_session(
    factory: FakeFactory, listed: list, ingest: FakeIngestion
) -> None:
    with_sources(listed, 1, 2, 3)

    run(factory)

    assert len(factory.sessions) == 4  # listing + one per source
    used = [call.session for call in ingest.calls]
    assert used == factory.sessions[1:]
    assert len({id(session) for session in used}) == 3


def test_every_session_is_closed_after_use(
    factory: FakeFactory, listed: list, ingest: FakeIngestion
) -> None:
    with_sources(listed, 1, 2, 3)
    ingest.outcomes[2] = RuntimeError("boom")

    run(factory)

    assert all(session.closed for session in factory.sessions)
    assert factory.events.count("close 2") == 1  # closed once, by the context manager


# --- Failure isolation ----------------------------------------------------------------------


@pytest.mark.parametrize("status", [FetchStatus.FAILED, FetchStatus.PARTIAL])
def test_a_failed_or_partial_result_does_not_stop_later_sources(
    factory: FakeFactory, listed: list, ingest: FakeIngestion, status: FetchStatus
) -> None:
    with_sources(listed, 1, 2)
    ingest.outcomes[1] = status

    summary = run(factory)

    assert ingest.order == [1, 2]
    assert [r.status for r in summary.results] == [status, FetchStatus.SUCCESS]
    assert summary.errors == ()  # an ordinary outcome, not an exception


def test_an_unexpected_exception_is_kept_with_its_source_id(
    factory: FakeFactory, listed: list, ingest: FakeIngestion
) -> None:
    with_sources(listed, 7)
    error = RuntimeError("database went away")
    ingest.outcomes[7] = error

    summary = run(factory)

    assert summary.errors == (SourceIngestionError(source_id=7, error=error),)
    assert summary.errors[0].error is error  # the original object, not a copy
    assert summary.errors[0].error.__traceback__ is not None
    assert summary.results == ()


def test_later_sources_still_run_after_one_raises(
    factory: FakeFactory, listed: list, ingest: FakeIngestion
) -> None:
    with_sources(listed, 1, 2, 3)
    ingest.outcomes[1] = ValueError("first")
    ingest.outcomes[2] = LookupError("second")

    summary = run(factory)

    assert ingest.order == [1, 2, 3]
    assert [(e.source_id, type(e.error)) for e in summary.errors] == [
        (1, ValueError),
        (2, LookupError),
    ]
    assert [r.source_id for r in summary.results] == [3]


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt, SystemExit])
def test_interrupts_stop_the_run_and_close_the_active_session(
    factory: FakeFactory,
    listed: list,
    ingest: FakeIngestion,
    interrupt: type[BaseException],
) -> None:
    with_sources(listed, 1, 2, 3)
    raised = interrupt()
    ingest.outcomes[2] = raised

    with pytest.raises(interrupt) as caught:
        run(factory)

    assert caught.value is raised
    assert ingest.order == [1, 2]  # source 3 is never started
    assert len(factory.sessions) == 3
    assert all(session.closed for session in factory.sessions)
    assert factory.events[-2:] == ["ingest 2", "close 2"]


def test_a_listing_failure_propagates_and_closes_the_listing_session(
    factory: FakeFactory, listed: list, ingest: FakeIngestion
) -> None:
    error = ConnectionError("cannot list sources")
    listed.append(error)

    with pytest.raises(ConnectionError) as caught:
        run(factory)

    assert caught.value is error
    assert ingest.calls == []
    assert factory.events == ["open 0", "list", "close 0"]


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt, SystemExit])
def test_an_interrupt_while_listing_propagates(
    factory: FakeFactory,
    listed: list,
    ingest: FakeIngestion,
    interrupt: type[BaseException],
) -> None:
    listed.append(interrupt())

    with pytest.raises(interrupt):
        run(factory)

    assert ingest.calls == []
    assert factory.sessions[0].closed is True


# --- Summary --------------------------------------------------------------------------------


def test_summary_counts_for_mixed_outcomes(
    factory: FakeFactory, listed: list, ingest: FakeIngestion
) -> None:
    with_sources(listed, 1, 2, 3, 4, 5, 6, 7, 8)
    ingest.outcomes.update(
        {
            1: FetchStatus.SUCCESS,
            2: FetchStatus.PARTIAL,
            3: FetchStatus.FAILED,
            4: RuntimeError("unexpected"),
            5: FetchStatus.SUCCESS,
            6: FetchStatus.FAILED,
            7: FetchStatus.PARTIAL,
            8: FetchStatus.SUCCESS,
        }
    )

    summary = run(factory)

    assert summary.sources_selected == 8
    assert summary.processed == 8
    assert summary.succeeded == 3
    assert summary.partial == 2
    assert summary.failed == 2
    assert summary.error_count == 1
    assert [r.source_id for r in summary.results] == [1, 2, 3, 5, 6, 7, 8]
    assert [e.source_id for e in summary.errors] == [4]


def test_the_summary_is_immutable(
    factory: FakeFactory, listed: list, ingest: FakeIngestion
) -> None:
    with_sources(listed, 1)

    summary = run(factory)

    assert isinstance(summary.results, tuple)
    assert isinstance(summary.errors, tuple)
    with pytest.raises(AttributeError):
        summary.sources_selected = 5  # type: ignore[misc]


# --- Fetch ----------------------------------------------------------------------------------


def test_the_fetch_callable_is_passed_through_unchanged(
    factory: FakeFactory, listed: list, ingest: FakeIngestion
) -> None:
    with_sources(listed, 1, 2)

    def fetch(*args: object, **kwargs: object) -> None:
        raise AssertionError("the fake ingestion never fetches")

    run(factory, fetch=fetch)

    assert [call.fetch for call in ingest.calls] == [fetch, fetch]
    assert all(call.fetch is fetch for call in ingest.calls)


def test_the_real_fetcher_is_the_default(
    factory: FakeFactory, listed: list, ingest: FakeIngestion
) -> None:
    with_sources(listed, 1)

    ingest_all_sources(factory)  # type: ignore[arg-type]

    assert ingest.calls[0].fetch is fetch_feed
