"""Single-source ingestion against real PostgreSQL (opt-in, feedmind_test only).

Everything runs inside the ``test_db`` fixture's always-rolled-back transaction;
the service's commit()/rollback() act on SAVEPOINTs. That keeps the behaviour that
matters here: work committed in T1 survives a later rollback of T2. Setup helpers
commit for the same reason (see ``test_postgres_user_sources.py``).

No network: fetching is faked, and the autouse ``no_network`` fixture makes any
real DNS lookup or HTTP request fail the test.
"""

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from itertools import count
from typing import Any
from xml.sax.saxutils import escape

import httpx
import pytest
from sqlalchemy import Connection, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.ingestion import fetcher
from app.ingestion.fetcher import FetchErrorCode, FetchOutcome, FetchResult, fetch_feed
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
from app.repositories import fetch_log as fetch_log_repository
from app.repositories.source import IngestionSource
from app.services.ingestion import IngestionConflictError, ingest_source

pytestmark = pytest.mark.integration

_sequence = count(1)
OLD_ETAG = '"old-etag"'
OLD_MODIFIED = "Thu, 19 Nov 2026 08:00:00 GMT"
NEW_ETAG = '"new-etag"'
NEW_MODIFIED = "Fri, 20 Nov 2026 08:00:00 GMT"
LONG_AGO = datetime(2020, 1, 1, tzinfo=UTC)


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("a test tried to use the network")

    monkeypatch.setattr(fetcher, "system_resolver", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)


@pytest.fixture
def session(test_db: Connection) -> Iterator[Session]:
    # autoflush=False, like the application's own session factory.
    with Session(
        bind=test_db, autoflush=False, join_transaction_mode="create_savepoint"
    ) as session:
        yield session


# --- Builders ---------------------------------------------------------------------------


def category_ids(session: Session) -> list[int]:
    return list(session.scalars(select(Category.id).order_by(Category.id)))


def make_source(session: Session, **overrides: object) -> IngestionSource:
    """A committed source and the snapshot the service receives for it."""
    token = next(_sequence)
    values: dict[str, Any] = {
        "name": f"Ingest {token}",
        "feed_url": f"https://feeds.example.com/ingest-{token}/rss",
        "category_id": category_ids(session)[0],
        "etag": OLD_ETAG,
        "last_modified": OLD_MODIFIED,
        "last_successful_at": LONG_AGO,
    }
    values.update(overrides)
    source = Source(**values)
    session.add(source)
    session.flush()
    snapshot = IngestionSource(
        id=source.id,
        name=source.name,
        feed_url=source.feed_url,
        category_id=values["category_id"],
        etag=values["etag"],
        last_modified=values["last_modified"],
    )
    session.commit()  # releases the SAVEPOINT only
    return snapshot


def make_article(session: Session, url: str, **overrides: object) -> int:
    values: dict[str, Any] = {"canonical_url": url, "original_url": url, "title": "Old"}
    values.update(overrides)
    article = Article(**values)
    session.add(article)
    session.flush()
    article_id = article.id
    session.commit()
    return article_id


def map_article(
    session: Session, article_id: int, source: IngestionSource, guid: str | None
) -> None:
    session.add(
        ArticleSource(article_id=article_id, source_id=source.id, external_guid=guid)
    )
    session.commit()


def item(
    name: str,
    *,
    url: str | None = None,
    guid: str | None = None,
    hours: int | None = 0,
    description: str | None = None,
    title: str | None = None,
) -> str:
    parts = [
        f"<title>{escape(name if title is None else title)}</title>",
        f"<link>{escape(url or f'https://news.example.com/{name}')}</link>",
    ]
    if guid is not None:
        parts.append(f'<guid isPermaLink="false">{escape(guid)}</guid>')
    if hours is not None:
        when = datetime(2026, 11, 1, tzinfo=UTC) + timedelta(hours=hours)
        parts.append(f"<pubDate>{when:%a, %d %b %Y %H:%M:%S} GMT</pubDate>")
    if description is not None:
        parts.append(f"<description>{escape(description)}</description>")
    return f"<item>{''.join(parts)}</item>"


def feed(*items: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
        f"<title>Feed</title>{''.join(items)}</channel></rss>"
    ).encode()


def result_of(outcome: FetchOutcome, **overrides: Any) -> FetchResult:
    values: dict[str, Any] = {
        "outcome": outcome,
        "url": "https://feeds.example.com/rss",
        "final_url": "https://feeds.example.com/rss",
        "status_code": 200,
        "content": None,
        "content_type": "application/rss+xml",
        "etag": NEW_ETAG,
        "last_modified": NEW_MODIFIED,
        "attempts": 1,
        "redirect_chain": (),
    }
    values.update(overrides)
    return FetchResult(**values)


def ok(content: bytes, **overrides: Any) -> FetchResult:
    return result_of(FetchOutcome.OK, content=content, **overrides)


@dataclass
class FakeFetch:
    """Returns a prepared result (or raises), recording what it was asked."""

    result: FetchResult | None = None
    raises: BaseException | None = None
    during: Any = None  # called while "on the network"
    calls: list[tuple[str, str | None, str | None]] = field(default_factory=list)

    def __call__(
        self, url: str, *, etag: str | None, last_modified: str | None
    ) -> FetchResult:
        self.calls.append((url, etag, last_modified))
        if self.during is not None:
            self.during()
        if self.raises is not None:
            raise self.raises
        assert self.result is not None
        return self.result


def run(session: Session, source: IngestionSource, content: bytes):
    return ingest_source(session, source=source, fetch=FakeFetch(ok(content)))


# --- Reading back -----------------------------------------------------------------------


def stored_log(session: Session, source: IngestionSource) -> SourceFetchLog:
    return session.scalars(
        select(SourceFetchLog)
        .where(SourceFetchLog.source_id == source.id)
        .order_by(SourceFetchLog.id.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    ).one()


def stored_source(session: Session, source: IngestionSource) -> Source:
    return session.get(Source, source.id, populate_existing=True)


def articles_of(session: Session, source: IngestionSource) -> list[Article]:
    return list(
        session.scalars(
            select(Article)
            .join(ArticleSource, ArticleSource.article_id == Article.id)
            .where(ArticleSource.source_id == source.id)
            .order_by(Article.id)
            .execution_options(populate_existing=True)
        )
    )


def mappings_of(session: Session, source: IngestionSource) -> list[ArticleSource]:
    return list(
        session.scalars(
            select(ArticleSource)
            .where(ArticleSource.source_id == source.id)
            .order_by(ArticleSource.id)
            .execution_options(populate_existing=True)
        )
    )


def categories_of(session: Session, article_id: int) -> list[tuple[int, object]]:
    return [
        (row.category_id, row.confidence_score)
        for row in session.execute(
            select(ArticleCategory.category_id, ArticleCategory.confidence_score)
            .where(ArticleCategory.article_id == article_id)
            .order_by(ArticleCategory.category_id)
        )
    ]


def article_total(session: Session) -> int:
    return session.scalar(text("SELECT count(*) FROM articles"))


def assert_not_successful(session: Session, source: IngestionSource) -> None:
    """Failure bookkeeping: attempted, but success time and validators untouched."""
    row = stored_source(session, source)
    assert row.last_attempted_at is not None
    assert row.last_successful_at == LONG_AGO
    assert (row.etag, row.last_modified) == (OLD_ETAG, OLD_MODIFIED)


def assert_successful(session: Session, source: IngestionSource) -> None:
    row = stored_source(session, source)
    assert row.last_successful_at > LONG_AGO
    assert row.last_attempted_at is not None
    assert (row.etag, row.last_modified) == (NEW_ETAG, NEW_MODIFIED)


# --- T1: the attempt is committed before the network -------------------------------------


def test_the_running_log_is_committed_before_the_fetch_begins(
    session: Session,
) -> None:
    source = make_source(session)
    seen: dict[str, Any] = {}

    def during() -> None:
        seen["in_transaction"] = session.in_transaction()
        # A rollback now cannot remove the log: it is already committed.
        session.rollback()
        log = stored_log(session, source)
        row = stored_source(session, source)
        seen["log"] = (log.status, log.completed_at)
        seen["source"] = (row.last_attempted_at, row.last_successful_at, row.etag)
        session.rollback()  # end the read-only transaction these queries opened

    fetch = FakeFetch(ok(feed()), during=during)

    ingest_source(session, source=source, fetch=fetch)

    assert seen["in_transaction"] is False  # no transaction or connection held
    assert seen["log"] == (FetchStatus.RUNNING, None)
    attempted, successful, etag = seen["source"]
    assert attempted is not None
    assert (successful, etag) == (LONG_AGO, OLD_ETAG)


def test_the_stored_validators_are_sent_to_the_fetcher(session: Session) -> None:
    source = make_source(session)
    fetch = FakeFetch(ok(feed()))

    ingest_source(session, source=source, fetch=fetch)

    assert fetch.calls == [(source.feed_url, OLD_ETAG, OLD_MODIFIED)]


def test_an_unknown_source_fails_in_t1_without_fetching(session: Session) -> None:
    ghost = IngestionSource(
        987_654_321, "Ghost", "https://x.example.com", 1, None, None
    )
    fetch = FakeFetch(ok(feed()))

    with pytest.raises(IntegrityError):
        ingest_source(session, source=ghost, fetch=fetch)

    assert fetch.calls == []


# --- Success ------------------------------------------------------------------------------


def test_successful_ingestion_stores_articles_mappings_and_categories(
    session: Session,
) -> None:
    source = make_source(session)
    content = feed(
        item("one", guid="g1", hours=2, description="First <b>story</b>"),
        item("two", guid="g2", hours=1),
    )

    result = run(session, source, content)

    assert result.status is FetchStatus.SUCCESS
    assert (result.articles_found, result.articles_added) == (2, 2)
    assert result.http_status_code == 200
    assert result.error_message is None
    one, two = articles_of(session, source)
    assert (one.title, one.description) == ("one", "First story")
    assert one.canonical_url == "https://news.example.com/one"
    assert one.published_at == datetime(2026, 11, 1, 2, tzinfo=UTC)
    assert one.image_url is None and two.image_url is None
    assert [m.external_guid for m in mappings_of(session, source)] == ["g1", "g2"]
    for article in (one, two):
        assert categories_of(session, article.id) == [(source.category_id, None)]
    log = stored_log(session, source)
    assert log.id == result.log_id
    assert log.status is FetchStatus.SUCCESS
    assert (log.http_status_code, log.articles_found, log.articles_added) == (200, 2, 2)
    assert log.error_message is None
    assert log.completed_at >= log.started_at
    assert_successful(session, source)


def test_ingesting_the_same_feed_again_adds_nothing(session: Session) -> None:
    source = make_source(session)
    content = feed(item("one", guid="g1"), item("two"))
    run(session, source, content)
    before = article_total(session)

    again = run(session, source, content)

    assert again.status is FetchStatus.SUCCESS
    assert (again.articles_found, again.articles_added) == (2, 0)
    assert article_total(session) == before
    assert len(mappings_of(session, source)) == 2
    for article in articles_of(session, source):
        assert categories_of(session, article.id) == [(source.category_id, None)]


def test_a_valid_feed_without_entries_is_a_success(session: Session) -> None:
    source = make_source(session)

    result = run(session, source, feed())

    assert result.status is FetchStatus.SUCCESS
    assert (result.articles_found, result.articles_added) == (0, 0)
    assert_successful(session, source)


def test_a_200_without_validators_clears_the_stored_ones(session: Session) -> None:
    source = make_source(session)
    fetch = FakeFetch(ok(feed(), etag=None, last_modified=None))

    ingest_source(session, source=source, fetch=fetch)

    row = stored_source(session, source)
    assert (row.etag, row.last_modified) == (None, None)


# --- 304 and fetch failure -----------------------------------------------------------------


def test_http_304_is_a_success_with_nothing_found(session: Session) -> None:
    source = make_source(session)
    before = article_total(session)
    fetch = FakeFetch(result_of(FetchOutcome.NOT_MODIFIED, status_code=304))

    result = ingest_source(session, source=source, fetch=fetch)

    assert result.status is FetchStatus.SUCCESS
    assert result.http_status_code == 304
    assert (result.articles_found, result.articles_added) == (0, 0)
    assert stored_log(session, source).status is FetchStatus.SUCCESS
    assert article_total(session) == before
    assert_successful(session, source)


@pytest.mark.parametrize(
    ("code", "status_code", "message"),
    [
        (FetchErrorCode.SERVER_ERROR, 503, "HTTP 503"),
        (FetchErrorCode.TIMEOUT, None, "timed out"),
        (FetchErrorCode.UNSAFE_URL, None, "address is not public"),
    ],
)
def test_a_fetch_failure_is_recorded_and_returned(
    session: Session, code: FetchErrorCode, status_code: int | None, message: str
) -> None:
    source = make_source(session)
    fetch = FakeFetch(
        result_of(
            FetchOutcome.FAILED,
            status_code=status_code,
            error_code=code,
            error_message=message,
            etag='"must-not-be-stored"',
        )
    )

    result = ingest_source(session, source=source, fetch=fetch)

    assert result.status is FetchStatus.FAILED
    log = stored_log(session, source)
    assert log.status is FetchStatus.FAILED
    assert log.http_status_code == status_code
    assert log.error_message == f"{code.value}: {message}"
    assert (log.articles_found, log.articles_added) == (0, 0)
    assert log.completed_at is not None
    assert_not_successful(session, source)


# --- Malformed feeds and skipped entries ----------------------------------------------------


@pytest.mark.parametrize(
    "content",
    [b"<html><body>Not a feed<br></body>", b"\x00\x01 junk"],
    ids=["broken-html", "binary"],
)
def test_a_malformed_feed_without_valid_entries_fails(
    session: Session, content: bytes
) -> None:
    source = make_source(session)

    result = run(session, source, content)

    assert result.status is FetchStatus.FAILED
    assert result.error_message == "malformed_feed: no usable entries"
    assert result.http_status_code == 200
    assert (result.articles_found, result.articles_added) == (0, 0)
    assert stored_log(session, source).status is FetchStatus.FAILED
    # The new validators are not stored, or the next fetch would get a 304.
    assert_not_successful(session, source)


def test_a_malformed_feed_with_valid_entries_is_partial(session: Session) -> None:
    source = make_source(session)
    truncated = feed(item("kept", guid="k")).replace(b"</channel></rss>", b"")

    result = run(session, source, truncated)

    assert result.status is FetchStatus.PARTIAL
    assert result.articles_added == 1
    # Nothing was skipped: malformedness alone makes it PARTIAL.
    assert result.error_message == "feed is malformed"
    assert [a.title for a in articles_of(session, source)] == ["kept"]
    assert_successful(session, source)


def test_skipped_entries_make_the_attempt_partial(session: Session) -> None:
    source = make_source(session)
    content = feed(
        item("good", guid="g"),
        item("no-title", title=""),
        item("bad-url", url="ftp://news.example.com/x"),
        item("long-guid", guid="g" * 3000),
        item("also-no-title", title=""),
    )

    result = run(session, source, content)

    assert result.status is FetchStatus.PARTIAL
    assert (result.articles_found, result.articles_added) == (1, 1)
    assert result.error_message == (
        "4 entries skipped (guid_too_long=1, missing_title=2, unusable_url=1)"
    )
    assert stored_log(session, source).error_message == result.error_message
    assert_successful(session, source)


def test_a_well_formed_feed_with_only_skipped_entries_is_partial(
    session: Session,
) -> None:
    source = make_source(session)

    result = run(session, source, feed(item("x", title="")))

    assert result.status is FetchStatus.PARTIAL
    assert (result.articles_found, result.articles_added) == (0, 0)


# --- Newest 100 -----------------------------------------------------------------------------


def test_only_the_newest_hundred_valid_entries_are_processed(session: Session) -> None:
    source = make_source(session)
    # Oldest first, with an invalid entry that must not use up one of the 100 places.
    content = feed(
        item("invalid", title="", hours=500),
        *(item(f"n{hour}", guid=f"n{hour}", hours=hour) for hour in range(105)),
        item("undated", guid="u", hours=None),
    )

    result = run(session, source, content)

    assert (result.articles_found, result.articles_added) == (100, 100)
    stored = {a.title for a in articles_of(session, source)}
    assert stored == {f"n{hour}" for hour in range(5, 105)}


# --- Identity resolution ---------------------------------------------------------------------


def test_a_known_guid_identifies_the_article_even_if_the_url_changed(
    session: Session,
) -> None:
    source = make_source(session)
    original = make_article(session, "https://news.example.com/original")
    map_article(session, original, source, "stable")
    # Another article already lives at the new URL: the GUID still wins.
    bystander = make_article(session, "https://news.example.com/moved")
    before = article_total(session)

    result = run(
        session,
        source,
        feed(
            item(
                "retitled",
                url="https://news.example.com/moved",
                guid="stable",
                description="Late description",
            )
        ),
    )

    assert (result.articles_found, result.articles_added) == (1, 0)
    assert article_total(session) == before
    assert [(m.article_id, m.external_guid) for m in mappings_of(session, source)] == [
        (original, "stable")
    ]
    updated = session.get(Article, original, populate_existing=True)
    assert updated.description == "Late description"
    assert updated.title == "Old"  # only missing metadata is filled
    assert updated.canonical_url == "https://news.example.com/original"
    untouched = session.get(Article, bystander, populate_existing=True)
    assert untouched.description is None
    assert categories_of(session, original) == []  # no new mapping, no category


def test_the_canonical_url_reuses_an_article_from_another_source(
    session: Session,
) -> None:
    first_category, second_category = category_ids(session)[:2]
    first = make_source(session, category_id=first_category)
    second = make_source(session, category_id=second_category)
    run(session, first, feed(item("shared", guid="first-guid")))
    (article,) = articles_of(session, first)
    article_id = article.id
    before = article_total(session)

    result = run(
        session,
        second,
        feed(
            item(
                "shared",
                url="https://news.example.com/shared?utm_source=second",
                guid="second-guid",
                description="Filled by the second source",
            )
        ),
    )

    assert (result.articles_found, result.articles_added) == (1, 0)
    assert article_total(session) == before
    assert [(m.article_id, m.external_guid) for m in mappings_of(session, second)] == [
        (article_id, "second-guid")
    ]
    (reused,) = articles_of(session, second)
    assert reused.description == "Filled by the second source"
    assert categories_of(session, article_id) == [
        (first_category, None),
        (second_category, None),
    ]


def test_existing_metadata_is_not_overwritten(session: Session) -> None:
    source = make_source(session)
    make_article(session, "https://news.example.com/kept", description="Original")

    run(session, source, feed(item("kept", description="Replacement")))

    (article,) = articles_of(session, source)
    assert (article.description, article.title) == ("Original", "Old")


def test_a_url_match_already_mapped_keeps_its_guid_and_gets_no_category(
    session: Session,
) -> None:
    source = make_source(session)
    article_id = make_article(session, "https://news.example.com/mapped")
    map_article(session, article_id, source, "old-guid")

    result = run(session, source, feed(item("mapped", guid="new-guid")))

    assert result.status is FetchStatus.SUCCESS
    assert result.articles_added == 0
    assert [m.external_guid for m in mappings_of(session, source)] == ["old-guid"]
    assert categories_of(session, article_id) == []


def test_entries_without_guids_are_matched_by_url(session: Session) -> None:
    source = make_source(session)
    run(session, source, feed(item("plain")))

    again = run(session, source, feed(item("plain")))

    assert again.articles_added == 0
    assert len(mappings_of(session, source)) == 1


def test_duplicate_entries_in_one_feed_keep_the_first_selected(
    session: Session,
) -> None:
    source = make_source(session)
    content = feed(
        item("older-copy", url="https://news.example.com/dup", guid="a", hours=1),
        item("newer-copy", url="https://news.example.com/dup", guid="b", hours=5),
        item("guid-first", guid="same", hours=4),
        item("guid-second", guid="same", hours=3),
    )

    result = run(session, source, content)

    assert result.status is FetchStatus.SUCCESS
    assert (result.articles_found, result.articles_added) == (4, 2)
    assert sorted(a.title for a in articles_of(session, source)) == [
        "guid-first",
        "newer-copy",
    ]


# --- Transaction ownership ------------------------------------------------------------------


@pytest.fixture
def transaction_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    for name in ("commit", "rollback"):
        original = getattr(Session, name)

        def spy(self: Session, _name: str = name, _original: Any = original) -> None:
            calls.append(_name)
            _original(self)

        monkeypatch.setattr(Session, name, spy)
    return calls


@pytest.mark.parametrize(
    "fetched",
    [
        ok(feed(item("a"))),
        result_of(FetchOutcome.NOT_MODIFIED, status_code=304),
        result_of(
            FetchOutcome.FAILED,
            status_code=None,
            error_code=FetchErrorCode.TIMEOUT,
            error_message="timed out",
        ),
    ],
    ids=["ok", "not-modified", "failed"],
)
def test_each_normal_attempt_commits_twice_and_never_rolls_back(
    session: Session, transaction_calls: list[str], fetched: FetchResult
) -> None:
    source = make_source(session)
    transaction_calls.clear()

    ingest_source(session, source=source, fetch=FakeFetch(fetched))

    assert transaction_calls == ["commit", "commit"]
    assert session.in_transaction() is False


# --- T2 rollback and T3 ----------------------------------------------------------------------


def test_a_processing_error_rolls_back_t2_and_marks_the_log_failed(
    session: Session, monkeypatch: pytest.MonkeyPatch, transaction_calls: list[str]
) -> None:
    source = make_source(session)
    before = article_total(session)
    original = article_repository.assign_category
    calls = count()

    def fail_on_second(*args: Any, **kwargs: Any) -> bool:
        if next(calls) == 1:  # the first article is already written
            raise RuntimeError("secret detail")
        return original(*args, **kwargs)

    monkeypatch.setattr(article_repository, "assign_category", fail_on_second)
    transaction_calls.clear()

    with pytest.raises(RuntimeError, match="secret detail"):
        run(session, source, feed(item("a"), item("b"), item("c")))

    assert transaction_calls == ["commit", "rollback", "commit"]
    assert article_total(session) == before
    assert mappings_of(session, source) == []
    log = stored_log(session, source)
    assert log.status is FetchStatus.FAILED
    assert log.error_message == "processing_error: RuntimeError"
    assert log.http_status_code == 200
    assert (log.articles_found, log.articles_added) == (3, 0)
    assert log.completed_at is not None
    assert_not_successful(session, source)


def test_database_errors_are_stored_without_sql_or_parameters(
    session: Session,
) -> None:
    source = make_source(session)
    # A category that does not exist: assigning it violates a foreign key.
    broken = IngestionSource(
        source.id,
        source.name,
        source.feed_url,
        987_654_321,
        source.etag,
        source.last_modified,
    )

    with pytest.raises(IntegrityError):
        run(session, broken, feed(item("secret-title")))

    log = stored_log(session, source)
    assert log.error_message == "processing_error: IntegrityError"
    assert articles_of(session, source) == []
    assert_not_successful(session, source)


def test_an_exception_from_the_fetcher_is_recorded_and_raised(
    session: Session,
) -> None:
    source = make_source(session)

    with pytest.raises(LookupError):
        ingest_source(session, source=source, fetch=FakeFetch(raises=LookupError("x")))

    log = stored_log(session, source)
    assert log.status is FetchStatus.FAILED
    assert log.error_message == "processing_error: LookupError"
    assert log.http_status_code is None
    assert_not_successful(session, source)


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt, SystemExit])
def test_interrupts_are_not_caught(
    session: Session,
    transaction_calls: list[str],
    interrupt: type[BaseException],
) -> None:
    source = make_source(session)
    transaction_calls.clear()

    with pytest.raises(interrupt):
        ingest_source(session, source=source, fetch=FakeFetch(raises=interrupt()))

    assert transaction_calls == ["commit"]  # only T1: no rollback, no T3
    assert stored_log(session, source).status is FetchStatus.RUNNING


def test_a_failure_while_finalising_in_t2_is_recovered_by_t3(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = make_source(session)
    original = fetch_log_repository.finish
    calls = count()

    def fail_once(*args: Any, **kwargs: Any) -> bool:
        if next(calls) == 0:
            raise RuntimeError("finalising failed")
        return original(*args, **kwargs)

    monkeypatch.setattr(fetch_log_repository, "finish", fail_once)

    with pytest.raises(RuntimeError, match="finalising failed"):
        run(session, source, feed(item("a")))

    assert articles_of(session, source) == []
    assert stored_log(session, source).status is FetchStatus.FAILED
    assert_not_successful(session, source)


def test_if_recording_the_failure_fails_the_original_error_is_raised(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = make_source(session)
    primary = ValueError("primary problem")

    def broken_finish(*args: Any, **kwargs: Any) -> bool:
        raise ConnectionError("secondary secret")

    monkeypatch.setattr(fetch_log_repository, "finish", broken_finish)

    with pytest.raises(ValueError, match="primary problem") as raised:
        ingest_source(session, source=source, fetch=FakeFetch(raises=primary))

    assert raised.value is primary
    (note,) = raised.value.__notes__
    assert "also failed (ConnectionError)" in note
    assert "may remain RUNNING" in note
    assert "secondary secret" not in note
    assert isinstance(raised.value.__context__, ConnectionError)
    assert session.in_transaction() is False
    assert stored_log(session, source).status is FetchStatus.RUNNING


def test_a_failing_rollback_does_not_replace_the_original_error(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = make_source(session)

    def broken_rollback(self: Session) -> None:
        raise ConnectionError("connection lost")

    def during() -> None:
        monkeypatch.setattr(Session, "rollback", broken_rollback)

    fetch = FakeFetch(raises=ValueError("primary"), during=during)

    with pytest.raises(ValueError, match="primary") as raised:
        ingest_source(session, source=source, fetch=fetch)

    monkeypatch.undo()
    assert "also failed (ConnectionError)" in raised.value.__notes__[0]


def test_a_finished_log_is_never_overwritten(session: Session) -> None:
    source = make_source(session)
    before = article_total(session)

    def finalised_elsewhere() -> None:
        fetch_log_repository.finish(
            session,
            log_id=stored_log(session, source).id,
            status=FetchStatus.FAILED,
            articles_found=7,
            articles_added=0,
            error_message="closed by someone else",
        )
        session.commit()

    fetch = FakeFetch(ok(feed(item("a"))), during=finalised_elsewhere)

    with pytest.raises(IngestionConflictError, match="no longer RUNNING"):
        ingest_source(session, source=source, fetch=fetch)

    log = stored_log(session, source)
    assert log.status is FetchStatus.FAILED
    assert log.error_message == "closed by someone else"
    assert log.articles_found == 7
    assert article_total(session) == before  # T2 was rolled back
    assert_not_successful(session, source)


def test_a_concurrently_taken_guid_fails_without_an_orphan_article(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = make_source(session)
    owner = make_article(session, "https://news.example.com/owner")
    map_article(session, owner, source, "contested")
    before = article_total(session)
    # As if the mapping appeared just after the service looked the GUID up.
    monkeypatch.setattr(
        article_repository, "get_source_mappings_by_guids", lambda *a, **k: {}
    )

    with pytest.raises(IngestionConflictError, match="GUID"):
        run(session, source, feed(item("newcomer", guid="contested")))

    assert article_total(session) == before
    assert [m.article_id for m in mappings_of(session, source)] == [owner]
    assert stored_log(session, source).status is FetchStatus.FAILED


# --- Documents that are not feeds ------------------------------------------------------------

ITEM_XML = "<item><title>T</title><link>https://news.example.com/stray</link></item>"
ATOM_NS = "http://www.w3.org/2005/Atom"


@pytest.mark.parametrize(
    "content",
    [
        b'<?xml version="1.0"?><root><a/></root>',
        b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"/>',
        b"<Error><Code>AccessDenied</Code></Error>",
        b"<html><body><p>Down for maintenance</p></body></html>",
        f"<root>{ITEM_XML}</root>".encode(),  # item-like elements, but no feed
        b"",
    ],
    ids=["other-xml", "sitemap", "api-error", "html", "stray-items", "empty-body"],
)
def test_a_document_that_is_not_a_feed_fails(session: Session, content: bytes) -> None:
    source = make_source(session)
    before = article_total(session)

    result = run(session, source, content)

    assert result.status is FetchStatus.FAILED
    assert result.error_message == "not_a_feed: not an RSS or Atom document"
    assert result.http_status_code == 200
    assert (result.articles_found, result.articles_added) == (0, 0)
    assert stored_log(session, source).status is FetchStatus.FAILED
    assert article_total(session) == before
    assert_not_successful(session, source)  # its validators are not stored


@pytest.mark.parametrize(
    "content",
    [
        b'<rss version="2.0"><channel><title>t</title></channel></rss>',
        b"<rss><channel/></rss>",
        f'<feed xmlns="{ATOM_NS}"><title>t</title></feed>'.encode(),
        (
            b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
            b'xmlns="http://purl.org/rss/1.0/"><channel/></rdf:RDF>'
        ),
    ],
    ids=["rss2", "rss-unversioned", "atom", "rss1-rdf"],
)
def test_an_empty_rss_or_atom_feed_is_still_a_success(
    session: Session, content: bytes
) -> None:
    source = make_source(session)

    result = run(session, source, content)

    assert result.status is FetchStatus.SUCCESS
    assert result.error_message is None
    assert (result.articles_found, result.articles_added) == (0, 0)
    assert_successful(session, source)


# --- last_attempted_at is the start of the attempt -------------------------------------------


@pytest.mark.parametrize(
    ("fetch", "status"),
    [
        (FakeFetch(ok(feed(item("a")))), FetchStatus.SUCCESS),
        (FakeFetch(ok(feed(item("a"), item("b", title="")))), FetchStatus.PARTIAL),
        (
            FakeFetch(result_of(FetchOutcome.NOT_MODIFIED, status_code=304)),
            FetchStatus.SUCCESS,
        ),
        (
            FakeFetch(
                result_of(
                    FetchOutcome.FAILED,
                    status_code=500,
                    error_code=FetchErrorCode.SERVER_ERROR,
                    error_message="HTTP 500",
                )
            ),
            FetchStatus.FAILED,
        ),
        (FakeFetch(ok(b"<root/>")), FetchStatus.FAILED),
        (FakeFetch(raises=RuntimeError("boom")), FetchStatus.FAILED),  # T3
    ],
    ids=["success", "partial", "not-modified", "fetch-failed", "not-a-feed", "t3"],
)
def test_finishing_an_attempt_does_not_move_its_start_time(
    session: Session, fetch: FakeFetch, status: FetchStatus
) -> None:
    source = make_source(session)
    assert stored_source(session, source).last_attempted_at is None
    session.rollback()
    marked: dict[str, datetime] = {}

    def during() -> None:
        # Every transaction in this test shares one now(), so move T1's value back:
        # a later write of now() would then be visible.
        written_by_t1 = stored_source(session, source).last_attempted_at
        assert written_by_t1 is not None
        marked["value"] = written_by_t1 - timedelta(hours=1)
        session.execute(
            text("UPDATE sources SET last_attempted_at = :at WHERE id = :id"),
            {"at": marked["value"], "id": source.id},
        )
        session.commit()

    fetch = FakeFetch(fetch.result, fetch.raises, during=during)
    if fetch.raises is None:
        ingest_source(session, source=source, fetch=fetch)
    else:
        with pytest.raises(RuntimeError):
            ingest_source(session, source=source, fetch=fetch)

    assert stored_log(session, source).status is status
    assert stored_source(session, source).last_attempted_at == marked["value"]


# --- With the real fetcher (fake transport and resolver) ------------------------------------


def test_the_real_fetcher_plugs_in_and_a_permanent_redirect_is_ignored(
    session: Session,
) -> None:
    source = make_source(session)
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(
                301, headers={"Location": "https://moved.example.com/rss"}
            )
        return httpx.Response(
            200,
            headers={"ETag": NEW_ETAG, "Last-Modified": NEW_MODIFIED},
            stream=httpx.ByteStream(feed(item("via-fetcher", guid="v"))),
        )

    fetch = partial(
        fetch_feed,
        transport=httpx.MockTransport(handler),
        resolver=lambda host, port: ["93.184.216.34"],
        sleep=lambda seconds: None,
    )

    result = ingest_source(session, source=source, fetch=fetch)

    assert result.status is FetchStatus.SUCCESS
    assert result.articles_added == 1
    assert requests[0].headers["If-None-Match"] == OLD_ETAG
    assert requests[0].headers["If-Modified-Since"] == OLD_MODIFIED
    assert stored_source(session, source).feed_url == source.feed_url  # unchanged
    assert_successful(session, source)
