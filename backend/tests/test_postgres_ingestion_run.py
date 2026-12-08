"""Multi-source orchestration against real PostgreSQL (opt-in, feedmind_test only).

Everything runs inside the ``test_db`` fixture's always-rolled-back transaction.
The orchestrator's sessions come from a ``sessionmaker`` bound to that connection
in ``create_savepoint`` mode, so each session's commits release SAVEPOINTs and
the real ``ingest_source`` (T1, T2 and T3) runs unchanged. The seeded sources
are deactivated inside the same transaction, so the rollback restores them.

No network: fetching is faked per feed URL, and the autouse ``no_network``
fixture makes any real DNS lookup or HTTP request fail the test.
"""

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import count
from typing import Any

import httpx
import pytest
from sqlalchemy import Connection, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.ingestion import fetcher
from app.ingestion.fetcher import FetchErrorCode, FetchOutcome, FetchResult
from app.models import (
    Article,
    ArticleCategory,
    ArticleSource,
    Category,
    FetchStatus,
    Source,
    SourceFetchLog,
)
from app.repositories import article as article_repository
from app.repositories.source import IngestionSource
from app.services import ingestion as ingestion_service
from app.services.ingestion_run import ingest_all_sources

pytestmark = pytest.mark.integration

_sequence = count(1)
OLD_ETAG = '"old-etag"'
NEW_ETAG = '"new-etag"'
LONG_AGO = datetime(2020, 1, 1, tzinfo=UTC)


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("a test tried to use the network")

    monkeypatch.setattr(fetcher, "system_resolver", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)


@pytest.fixture
def only_ours(test_db: Connection) -> None:
    """Deactivate the seeded sources (rolled back) so runs see only the test's."""
    test_db.execute(text("UPDATE sources SET is_active = false"))


@pytest.fixture
def session(test_db: Connection, only_ours: None) -> Iterator[Session]:
    """The test's own session, for setup and for reading back."""
    with Session(
        bind=test_db, autoflush=False, join_transaction_mode="create_savepoint"
    ) as session:
        yield session


class TrackingSession(Session):
    """A real Session that remembers whether it was closed."""

    closed: bool = False

    def close(self) -> None:
        self.closed = True
        super().close()


@dataclass
class RecordingFactory:
    """A real ``sessionmaker`` that keeps every session it creates."""

    maker: sessionmaker[TrackingSession]
    sessions: list[TrackingSession] = field(default_factory=list)

    def __call__(self) -> TrackingSession:
        session = self.maker()
        self.sessions.append(session)
        return session


@pytest.fixture
def factory(test_db: Connection) -> RecordingFactory:
    return RecordingFactory(
        sessionmaker(
            bind=test_db,
            class_=TrackingSession,
            autoflush=False,
            join_transaction_mode="create_savepoint",
        )
    )


@pytest.fixture
def ingest_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, Session]]:
    """Record which session each source was given; the real service still runs."""
    calls: list[tuple[int, Session]] = []
    real = ingestion_service.ingest_source

    def recording(db: Session, *, source: IngestionSource, fetch: Any) -> Any:
        calls.append((source.id, db))
        return real(db, source=source, fetch=fetch)

    monkeypatch.setattr(ingestion_service, "ingest_source", recording)
    return calls


# --- Builders ---------------------------------------------------------------------------


def make_source(session: Session, **overrides: object) -> Source:
    token = next(_sequence)
    values: dict[str, Any] = {
        "name": f"Run {token}",
        "feed_url": f"https://feeds.example.com/run-{token}/rss",
        "category_id": session.scalars(
            select(Category.id).order_by(Category.id)
        ).first(),
        "etag": OLD_ETAG,
        "last_successful_at": LONG_AGO,
    }
    values.update(overrides)
    source = Source(**values)
    session.add(source)
    session.flush()
    session.commit()  # releases the SAVEPOINT only
    return source


def item(name: str, *, hours: int = 0) -> str:
    when = datetime(2026, 11, 1, tzinfo=UTC) + timedelta(hours=hours)
    return (
        f"<item><title>{name}</title>"
        f"<link>https://news.example.com/{name}</link>"
        f'<guid isPermaLink="false">guid-{name}</guid>'
        f"<pubDate>{when:%a, %d %b %Y %H:%M:%S} GMT</pubDate></item>"
    )


def feed(*items: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
        f"<title>Feed</title>{''.join(items)}</channel></rss>"
    ).encode()


def fetched(outcome: FetchOutcome, **overrides: Any) -> FetchResult:
    values: dict[str, Any] = {
        "outcome": outcome,
        "url": "https://feeds.example.com/rss",
        "final_url": "https://feeds.example.com/rss",
        "status_code": 200,
        "content": None,
        "content_type": "application/rss+xml",
        "etag": NEW_ETAG,
        "last_modified": None,
        "attempts": 1,
        "redirect_chain": (),
    }
    values.update(overrides)
    return FetchResult(**values)


@dataclass
class FetchByUrl:
    """Answers each feed URL with a prepared result; fails for any other URL."""

    results: dict[str, FetchResult] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)

    def __call__(
        self, url: str, *, etag: str | None, last_modified: str | None
    ) -> FetchResult:
        self.calls.append(url)
        return self.results[url]


# --- Reading back -----------------------------------------------------------------------


def logs_of(session: Session, source: Source) -> list[SourceFetchLog]:
    return list(
        session.scalars(
            select(SourceFetchLog)
            .where(SourceFetchLog.source_id == source.id)
            .order_by(SourceFetchLog.id)
            .execution_options(populate_existing=True)
        )
    )


def articles_of(session: Session, source: Source) -> list[Article]:
    return list(
        session.scalars(
            select(Article)
            .join(ArticleSource, ArticleSource.article_id == Article.id)
            .where(ArticleSource.source_id == source.id)
            .order_by(Article.id)
        )
    )


def mappings_of(session: Session, source: Source) -> list[ArticleSource]:
    return list(
        session.scalars(
            select(ArticleSource)
            .where(ArticleSource.source_id == source.id)
            .order_by(ArticleSource.id)
        )
    )


def category_ids_of(session: Session, article_id: int) -> list[int]:
    return list(
        session.scalars(
            select(ArticleCategory.category_id).where(
                ArticleCategory.article_id == article_id
            )
        )
    )


def reload(session: Session, source: Source) -> Source:
    return session.get(Source, source.id, populate_existing=True)


# --- End-to-end run ---------------------------------------------------------------------


@dataclass
class Scenario:
    succeeds: Source
    raises: Source
    fetch_fails: Source
    inactive: Source
    fetch: FetchByUrl
    error: RuntimeError


@pytest.fixture
def scenario(session: Session, monkeypatch: pytest.MonkeyPatch) -> Scenario:
    """Three active sources (success, unexpected error, fetch failure) and an
    inactive one, created in that order, so their ids ascend in that order."""
    succeeds = make_source(session)
    raises = make_source(session)
    fetch_fails = make_source(session)
    inactive = make_source(session, is_active=False)

    fetch = FetchByUrl()
    fetch.results[succeeds.feed_url] = fetched(
        FetchOutcome.OK, content=feed(item("ok-1", hours=1), item("ok-2"))
    )
    fetch.results[raises.feed_url] = fetched(
        FetchOutcome.OK, content=feed(item("boom-1"))
    )
    fetch.results[fetch_fails.feed_url] = fetched(
        FetchOutcome.FAILED,
        status_code=503,
        content_type=None,
        etag=None,
        error_code=FetchErrorCode.SERVER_ERROR,
        error_message="HTTP 503",
    )

    # An unexpected failure inside T2, at the repository boundary, for one
    # source's articles only: the real ingest_source must roll back and run T3.
    error = RuntimeError("insert failed")
    real_insert = article_repository.insert_article

    def insert_article(db: Session, **values: Any) -> Any:
        if values["canonical_url"].startswith("https://news.example.com/boom-"):
            raise error
        return real_insert(db, **values)

    monkeypatch.setattr(article_repository, "insert_article", insert_article)
    return Scenario(succeeds, raises, fetch_fails, inactive, fetch, error)


def test_a_run_processes_active_sources_in_id_order(
    scenario: Scenario, factory: RecordingFactory
) -> None:
    summary = ingest_all_sources(factory, fetch=scenario.fetch)

    expected = [scenario.succeeds, scenario.raises, scenario.fetch_fails]
    assert [s.id for s in expected] == sorted(s.id for s in expected)
    assert scenario.fetch.calls == [s.feed_url for s in expected]
    assert summary.sources_selected == 3
    assert summary.processed == 3
    assert [r.source_id for r in summary.results] == [
        scenario.succeeds.id,
        scenario.fetch_fails.id,
    ]
    assert [e.source_id for e in summary.errors] == [scenario.raises.id]
    assert (
        summary.succeeded,
        summary.partial,
        summary.failed,
        summary.error_count,
    ) == (1, 0, 1, 1)


def test_the_successful_source_stores_its_articles(
    scenario: Scenario, factory: RecordingFactory, session: Session
) -> None:
    summary = ingest_all_sources(factory, fetch=scenario.fetch)

    source = scenario.succeeds
    result = summary.results[0]
    assert (result.status, result.articles_found, result.articles_added) == (
        FetchStatus.SUCCESS,
        2,
        2,
    )
    (log,) = logs_of(session, source)
    assert log.id == result.log_id
    assert (log.status, log.articles_found, log.articles_added) == (
        FetchStatus.SUCCESS,
        2,
        2,
    )
    assert log.completed_at is not None

    articles = articles_of(session, source)
    assert sorted(a.canonical_url for a in articles) == [
        "https://news.example.com/ok-1",
        "https://news.example.com/ok-2",
    ]
    assert sorted(m.external_guid for m in mappings_of(session, source)) == [
        "guid-ok-1",
        "guid-ok-2",
    ]
    for article in articles:
        assert category_ids_of(session, article.id) == [source.category_id]

    row = reload(session, source)
    assert row.last_successful_at > LONG_AGO
    assert row.etag == NEW_ETAG


def test_an_ordinary_fetch_failure_is_a_failed_result(
    scenario: Scenario, factory: RecordingFactory, session: Session
) -> None:
    summary = ingest_all_sources(factory, fetch=scenario.fetch)

    source = scenario.fetch_fails
    result = summary.results[1]
    assert result.source_id == source.id
    assert result.status is FetchStatus.FAILED
    assert result.error_message == "server_error: HTTP 503"
    (log,) = logs_of(session, source)
    assert (log.id, log.status, log.http_status_code) == (
        result.log_id,
        FetchStatus.FAILED,
        503,
    )
    assert mappings_of(session, source) == []
    row = reload(session, source)
    assert row.last_attempted_at is not None
    assert (row.last_successful_at, row.etag) == (LONG_AGO, OLD_ETAG)


def test_an_unexpected_exception_is_in_the_summary_and_its_log_is_failed(
    scenario: Scenario, factory: RecordingFactory, session: Session
) -> None:
    summary = ingest_all_sources(factory, fetch=scenario.fetch)

    source = scenario.raises
    (error,) = summary.errors
    assert error.source_id == source.id
    assert error.error is scenario.error  # the original object

    # T3 recorded the failure; T2's work was rolled back.
    (log,) = logs_of(session, source)
    assert log.status is FetchStatus.FAILED
    assert log.error_message == "processing_error: RuntimeError"
    assert log.http_status_code == 200
    assert (log.articles_found, log.articles_added) == (1, 0)
    assert log.completed_at is not None
    assert articles_of(session, source) == []
    assert mappings_of(session, source) == []
    row = reload(session, source)
    assert row.last_attempted_at is not None
    assert (row.last_successful_at, row.etag) == (LONG_AGO, OLD_ETAG)


def test_an_inactive_source_is_untouched(
    scenario: Scenario, factory: RecordingFactory, session: Session
) -> None:
    ingest_all_sources(factory, fetch=scenario.fetch)

    source = scenario.inactive
    assert source.feed_url not in scenario.fetch.calls
    assert logs_of(session, source) == []
    assert mappings_of(session, source) == []
    row = reload(session, source)
    assert row.last_attempted_at is None
    assert (row.last_successful_at, row.etag) == (LONG_AGO, OLD_ETAG)


def test_no_running_logs_are_left_behind(
    scenario: Scenario, factory: RecordingFactory, session: Session
) -> None:
    ingest_all_sources(factory, fetch=scenario.fetch)

    statuses = session.scalars(
        select(SourceFetchLog.status).execution_options(populate_existing=True)
    ).all()
    assert len(statuses) == 3  # one per active source
    assert FetchStatus.RUNNING not in statuses


def test_each_source_uses_its_own_session_and_all_are_closed(
    scenario: Scenario,
    factory: RecordingFactory,
    ingest_calls: list[tuple[int, Session]],
) -> None:
    ingest_all_sources(factory, fetch=scenario.fetch)

    assert [source_id for source_id, _ in ingest_calls] == [
        scenario.succeeds.id,
        scenario.raises.id,
        scenario.fetch_fails.id,
    ]
    listing, *per_source = factory.sessions
    assert per_source == [db for _, db in ingest_calls]
    assert len({id(db) for db in factory.sessions}) == 4
    assert listing not in per_source
    assert all(db.closed for db in factory.sessions)


# --- Real sessionmaker ------------------------------------------------------------------


def test_works_with_a_plain_sessionmaker(test_db: Connection, session: Session) -> None:
    source = make_source(session)
    fetch = FetchByUrl(
        {source.feed_url: fetched(FetchOutcome.NOT_MODIFIED, status_code=304)}
    )
    maker = sessionmaker(
        bind=test_db, autoflush=False, join_transaction_mode="create_savepoint"
    )

    summary = ingest_all_sources(maker, fetch=fetch)

    assert summary.sources_selected == 1
    (result,) = summary.results
    assert (result.source_id, result.status) == (source.id, FetchStatus.SUCCESS)
    (log,) = logs_of(session, source)
    assert log.status is FetchStatus.SUCCESS


def test_no_active_sources_gives_an_empty_summary(
    factory: RecordingFactory, session: Session
) -> None:
    make_source(session, is_active=False)

    summary = ingest_all_sources(factory, fetch=FetchByUrl())

    assert (summary.sources_selected, summary.results, summary.errors) == (0, (), ())
    assert len(factory.sessions) == 1
    assert session.scalar(text("SELECT count(*) FROM source_fetch_logs")) == 0
