"""Fetch-log and source ingestion repositories against real PostgreSQL.

Opt-in, ``feedmind_test`` only. Everything runs inside the ``test_db`` fixture's
always-rolled-back transaction, through a session joined to it with a SAVEPOINT.
Nothing is committed, and one test proves the repositories do not commit either.

Expected database failures are wrapped in ``session.begin_nested()`` so the failed
statement only rolls back its own SAVEPOINT.
"""

from collections.abc import Iterator
from datetime import UTC, datetime
from itertools import count

import pytest
from sqlalchemy import Connection, event, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import FetchStatus, Source, SourceFetchLog
from app.repositories import fetch_log as fetch_log_repository
from app.repositories import source as source_repository
from app.repositories.source import UNCHANGED, IngestionSource

pytestmark = pytest.mark.integration

_sequence = count(1)


@pytest.fixture
def session(test_db: Connection) -> Iterator[Session]:
    # autoflush=False, like the application's own session factory.
    with Session(
        bind=test_db, autoflush=False, join_transaction_mode="create_savepoint"
    ) as session:
        yield session


def make_source(
    session: Session, *, is_active: bool = True, **overrides: object
) -> Source:
    token = next(_sequence)
    values: dict[str, object] = {
        "name": f"Source {token}",
        "feed_url": f"https://feeds.example.com/{token}/rss",
        "category_id": 1,
        "is_active": is_active,
    }
    values.update(overrides)
    source = Source(**values)
    session.add(source)
    session.flush()
    return source


def database_clock(session: Session) -> datetime:
    return session.scalar(text("SELECT clock_timestamp()"))


def constraint_of(error: IntegrityError) -> str:
    return error.orig.diag.constraint_name


# --- create_running ---------------------------------------------------------------------


def test_create_running_inserts_a_running_log(session: Session) -> None:
    source = make_source(session)

    log = fetch_log_repository.create_running(session, source_id=source.id)

    assert log.id is not None
    assert log.source_id == source.id
    assert log.status is FetchStatus.RUNNING
    assert log.http_status_code is None
    assert (log.articles_found, log.articles_added) == (0, 0)
    assert log.error_message is None
    assert log.started_at is not None
    assert log.completed_at is None
    stored = session.execute(
        text("SELECT status, completed_at FROM source_fetch_logs WHERE id = :id"),
        {"id": log.id},
    ).one()
    assert (stored.status, stored.completed_at) == ("RUNNING", None)


def test_started_at_is_the_database_clock(session: Session) -> None:
    source = make_source(session)
    before = database_clock(session)

    log = fetch_log_repository.create_running(session, source_id=source.id)

    after = database_clock(session)
    assert before <= log.started_at <= after
    assert log.started_at.tzinfo is not None


def test_create_running_for_an_unknown_source_is_a_foreign_key_error(
    session: Session,
) -> None:
    with pytest.raises(IntegrityError) as error, session.begin_nested():
        fetch_log_repository.create_running(session, source_id=987_654_321)

    assert "fk_source_fetch_logs_source_id_sources" in constraint_of(error.value)


def test_a_source_can_have_many_logs_each_with_its_own_start_time(
    session: Session,
) -> None:
    source = make_source(session)

    first = fetch_log_repository.create_running(session, source_id=source.id)
    second = fetch_log_repository.create_running(session, source_id=source.id)

    assert first.id != second.id
    assert second.started_at > first.started_at  # real time, not transaction start


# --- finish -----------------------------------------------------------------------------


def test_finish_records_the_final_outcome(session: Session) -> None:
    source = make_source(session)
    log = fetch_log_repository.create_running(session, source_id=source.id)
    before = database_clock(session)

    finished = fetch_log_repository.finish(
        session,
        log_id=log.id,
        status=FetchStatus.SUCCESS,
        http_status_code=200,
        articles_found=12,
        articles_added=5,
    )

    after = database_clock(session)
    assert finished is True
    # The loaded instance reflects the update without an explicit refresh.
    assert log.status is FetchStatus.SUCCESS
    assert log.http_status_code == 200
    assert (log.articles_found, log.articles_added) == (12, 5)
    assert log.error_message is None
    assert before <= log.completed_at <= after
    assert log.completed_at >= log.started_at


@pytest.mark.parametrize(
    ("status", "http_status", "message"),
    [
        (FetchStatus.SUCCESS, 304, None),  # not modified
        (FetchStatus.PARTIAL, 200, "2 of 10 entries were skipped"),
        (FetchStatus.FAILED, 503, "server_error"),
        (FetchStatus.FAILED, None, "timeout"),  # no HTTP response at all
    ],
)
def test_every_final_status_is_accepted(
    session: Session, status: FetchStatus, http_status: int | None, message: str | None
) -> None:
    source = make_source(session)
    log = fetch_log_repository.create_running(session, source_id=source.id)

    assert fetch_log_repository.finish(
        session,
        log_id=log.id,
        status=status,
        http_status_code=http_status,
        articles_found=0,
        articles_added=0,
        error_message=message,
    )

    session.refresh(log)
    assert log.status is status
    assert log.http_status_code == http_status
    assert log.error_message == message
    assert log.completed_at is not None


def test_finish_defaults_leave_http_status_and_error_empty(session: Session) -> None:
    source = make_source(session)
    log = fetch_log_repository.create_running(session, source_id=source.id)

    fetch_log_repository.finish(
        session,
        log_id=log.id,
        status=FetchStatus.SUCCESS,
        articles_found=1,
        articles_added=1,
    )

    session.refresh(log)
    assert (log.http_status_code, log.error_message) == (None, None)


def test_a_log_cannot_be_finished_as_running(session: Session) -> None:
    source = make_source(session)
    log = fetch_log_repository.create_running(session, source_id=source.id)

    with pytest.raises(ValueError, match="RUNNING"):
        fetch_log_repository.finish(
            session,
            log_id=log.id,
            status=FetchStatus.RUNNING,
            articles_found=0,
            articles_added=0,
        )

    session.refresh(log)
    assert log.status is FetchStatus.RUNNING
    assert log.completed_at is None


def test_a_log_is_finished_only_once(session: Session) -> None:
    source = make_source(session)
    log = fetch_log_repository.create_running(session, source_id=source.id)
    fetch_log_repository.finish(
        session,
        log_id=log.id,
        status=FetchStatus.SUCCESS,
        http_status_code=200,
        articles_found=3,
        articles_added=3,
    )
    session.refresh(log)
    completed_at = log.completed_at

    again = fetch_log_repository.finish(
        session,
        log_id=log.id,
        status=FetchStatus.FAILED,
        http_status_code=500,
        articles_found=0,
        articles_added=0,
        error_message="too late",
    )

    assert again is False
    session.refresh(log)
    assert log.status is FetchStatus.SUCCESS
    assert log.http_status_code == 200
    assert (log.articles_found, log.articles_added) == (3, 3)
    assert log.error_message is None
    assert log.completed_at == completed_at


def test_finishing_an_unknown_log_is_false(session: Session) -> None:
    assert (
        fetch_log_repository.finish(
            session,
            log_id=987_654_321,
            status=FetchStatus.FAILED,
            articles_found=0,
            articles_added=0,
        )
        is False
    )


def test_finish_only_touches_the_given_log(session: Session) -> None:
    source = make_source(session)
    first = fetch_log_repository.create_running(session, source_id=source.id)
    second = fetch_log_repository.create_running(session, source_id=source.id)

    fetch_log_repository.finish(
        session,
        log_id=first.id,
        status=FetchStatus.FAILED,
        articles_found=0,
        articles_added=0,
        error_message="boom",
    )

    session.refresh(second)
    assert second.status is FetchStatus.RUNNING
    assert second.completed_at is None


@pytest.mark.parametrize(
    ("found", "added", "constraint"),
    [
        (-1, 0, "articles_found_non_negative"),
        (0, -1, "articles_added_non_negative"),
    ],
)
def test_negative_counts_violate_the_check_constraints(
    session: Session, found: int, added: int, constraint: str
) -> None:
    source = make_source(session)
    log = fetch_log_repository.create_running(session, source_id=source.id)

    with pytest.raises(IntegrityError) as error, session.begin_nested():
        fetch_log_repository.finish(
            session,
            log_id=log.id,
            status=FetchStatus.SUCCESS,
            articles_found=found,
            articles_added=added,
        )

    assert constraint in constraint_of(error.value)
    session.refresh(log)  # the failed update left the row RUNNING
    assert log.status is FetchStatus.RUNNING
    assert log.completed_at is None


def test_the_database_rejects_completion_before_start(session: Session) -> None:
    """The invariant the database clock keeps: ``completed_at >= started_at``."""
    source = make_source(session)
    log = fetch_log_repository.create_running(session, source_id=source.id)

    with pytest.raises(IntegrityError) as error, session.begin_nested():
        session.execute(
            text(
                "UPDATE source_fetch_logs SET completed_at = started_at - interval '1 second' "
                "WHERE id = :id"
            ),
            {"id": log.id},
        )

    assert "completed_not_before_started" in constraint_of(error.value)


def test_the_database_rejects_an_unknown_status(session: Session) -> None:
    source = make_source(session)
    log = fetch_log_repository.create_running(session, source_id=source.id)

    with pytest.raises(IntegrityError) as error, session.begin_nested():
        session.execute(
            text("UPDATE source_fetch_logs SET status = 'DONE' WHERE id = :id"),
            {"id": log.id},
        )

    assert "ck_source_fetch_logs_status" in constraint_of(error.value)


def test_completion_never_precedes_start_even_back_to_back(session: Session) -> None:
    source = make_source(session)

    for _ in range(25):
        log = fetch_log_repository.create_running(session, source_id=source.id)
        assert fetch_log_repository.finish(
            session,
            log_id=log.id,
            status=FetchStatus.SUCCESS,
            articles_found=0,
            articles_added=0,
        )
        session.refresh(log)
        assert log.completed_at >= log.started_at


def test_timestamps_are_generated_by_the_database_not_sent_by_the_application(
    session: Session, test_db: Connection
) -> None:
    source = make_source(session)
    sent: list[tuple[str, object]] = []
    event.listen(
        test_db,
        "before_cursor_execute",
        lambda conn, cur, stmt, params, *args: sent.append((stmt, params)),
    )

    log = fetch_log_repository.create_running(session, source_id=source.id)
    fetch_log_repository.finish(
        session,
        log_id=log.id,
        status=FetchStatus.SUCCESS,
        articles_found=0,
        articles_added=0,
    )

    statements = [stmt for stmt, _params in sent]
    assert sum("clock_timestamp()" in stmt for stmt in statements) == 2
    for _stmt, params in sent:
        values = params.values() if isinstance(params, dict) else params
        assert not any(isinstance(value, datetime) for value in values)


def test_fetch_log_repository_never_commits_rolls_back_or_opens_savepoints(
    session: Session, test_db: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = make_source(session)
    transaction_events: list[str] = []
    for name in (
        "commit",
        "rollback",
        "savepoint",
        "rollback_savepoint",
        "release_savepoint",
    ):
        event.listen(
            test_db, name, lambda *args, _name=name: transaction_events.append(_name)
        )

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("a repository ended the transaction")

    monkeypatch.setattr(Session, "commit", forbidden)
    monkeypatch.setattr(Session, "rollback", forbidden)

    log = fetch_log_repository.create_running(session, source_id=source.id)
    fetch_log_repository.finish(
        session,
        log_id=log.id,
        status=FetchStatus.SUCCESS,
        articles_found=1,
        articles_added=1,
    )
    fetch_log_repository.finish(  # the already-finished path
        session,
        log_id=log.id,
        status=FetchStatus.FAILED,
        articles_found=0,
        articles_added=0,
    )
    source_repository.list_active_for_ingestion(session)
    source_repository.update_fetch_state(session, source_id=source.id, succeeded=True)

    assert transaction_events == []
    assert session.in_transaction()
    assert test_db.in_transaction()
    assert session.scalar(select(func.count()).select_from(SourceFetchLog)) >= 1


# --- Source bookkeeping ---------------------------------------------------------------------


def test_a_successful_fetch_records_attempt_success_and_validators(
    session: Session,
) -> None:
    source = make_source(session)
    assert (source.last_attempted_at, source.last_successful_at) == (None, None)
    now = session.scalar(text("SELECT now()"))

    updated = source_repository.update_fetch_state(
        session,
        source_id=source.id,
        succeeded=True,
        etag='"abc"',
        last_modified="Fri, 20 Nov 2026 08:00:00 GMT",
    )

    assert updated is True
    session.refresh(source)
    assert source.last_attempted_at == now  # the database's transaction time
    assert source.last_successful_at == now
    assert source.etag == '"abc"'
    assert source.last_modified == "Fri, 20 Nov 2026 08:00:00 GMT"


def test_a_failed_fetch_records_only_the_attempt(session: Session) -> None:
    source = make_source(
        session,
        etag='"kept"',
        last_modified="Thu, 19 Nov 2026 08:00:00 GMT",
        last_successful_at=datetime(2026, 11, 19, 8, tzinfo=UTC),
    )

    updated = source_repository.update_fetch_state(
        session, source_id=source.id, succeeded=False
    )

    assert updated is True
    session.refresh(source)
    assert source.last_attempted_at is not None
    assert source.last_successful_at == datetime(2026, 11, 19, 8, tzinfo=UTC)
    assert source.etag == '"kept"'
    assert source.last_modified == "Thu, 19 Nov 2026 08:00:00 GMT"


def test_not_modified_keeps_the_stored_validators(session: Session) -> None:
    """A 304 succeeds without new validators: ``UNCHANGED`` keeps what is stored."""
    source = make_source(
        session, etag='"v1"', last_modified="Thu, 19 Nov 2026 08:00:00 GMT"
    )

    source_repository.update_fetch_state(session, source_id=source.id, succeeded=True)

    session.refresh(source)
    assert source.last_successful_at is not None
    assert source.etag == '"v1"'
    assert source.last_modified == "Thu, 19 Nov 2026 08:00:00 GMT"


def test_none_clears_a_validator_the_server_stopped_sending(session: Session) -> None:
    source = make_source(
        session, etag='"v1"', last_modified="Thu, 19 Nov 2026 08:00:00 GMT"
    )

    source_repository.update_fetch_state(
        session,
        source_id=source.id,
        succeeded=True,
        etag=None,
        last_modified=UNCHANGED,
    )

    session.refresh(source)
    assert source.etag is None
    assert source.last_modified == "Thu, 19 Nov 2026 08:00:00 GMT"


def test_validators_cannot_be_stored_for_a_failed_fetch(session: Session) -> None:
    source = make_source(session, etag='"v1"')

    with pytest.raises(ValueError, match="successful"):
        source_repository.update_fetch_state(
            session, source_id=source.id, succeeded=False, etag='"v2"'
        )

    session.refresh(source)
    assert source.etag == '"v1"'
    assert source.last_attempted_at is None  # nothing was written


def test_later_attempts_move_the_timestamps_forward(session: Session) -> None:
    source = make_source(
        session,
        last_attempted_at=datetime(2020, 1, 1, tzinfo=UTC),
        last_successful_at=datetime(2020, 1, 1, tzinfo=UTC),
    )

    source_repository.update_fetch_state(session, source_id=source.id, succeeded=True)

    session.refresh(source)
    assert source.last_attempted_at > datetime(2020, 1, 1, tzinfo=UTC)
    assert source.last_successful_at == source.last_attempted_at


def test_bookkeeping_touches_only_the_given_source_and_its_fetch_columns(
    session: Session,
) -> None:
    target = make_source(session, name="Target", description="About")
    other = make_source(session, name="Other")

    source_repository.update_fetch_state(
        session, source_id=target.id, succeeded=True, etag='"x"'
    )

    session.refresh(target)
    session.refresh(other)
    assert (target.name, target.description, target.is_active) == (
        "Target",
        "About",
        True,
    )
    assert target.feed_url.endswith("/rss")
    assert (other.last_attempted_at, other.etag) == (None, None)


def test_finishing_a_successful_attempt_keeps_its_start_time(
    session: Session,
) -> None:
    started = datetime(2026, 11, 19, 8, tzinfo=UTC)
    source = make_source(session, last_attempted_at=started)

    assert source_repository.update_fetch_state(
        session,
        source_id=source.id,
        succeeded=True,
        etag='"new"',
        last_modified="lm",
        record_attempt=False,
    )

    session.refresh(source)
    assert source.last_attempted_at == started
    assert source.last_successful_at > started
    assert (source.etag, source.last_modified) == ('"new"', "lm")


def test_there_is_nothing_to_record_without_an_attempt_or_a_success(
    session: Session,
) -> None:
    source = make_source(session)

    with pytest.raises(ValueError, match="nothing to record"):
        source_repository.update_fetch_state(
            session, source_id=source.id, succeeded=False, record_attempt=False
        )

    session.refresh(source)
    assert source.last_attempted_at is None


def test_bookkeeping_for_an_unknown_source_is_false(session: Session) -> None:
    assert (
        source_repository.update_fetch_state(
            session, source_id=987_654_321, succeeded=True
        )
        is False
    )


def test_bookkeeping_applies_to_an_inactive_source_too(session: Session) -> None:
    source = make_source(session, is_active=False)

    assert source_repository.update_fetch_state(
        session, source_id=source.id, succeeded=False
    )

    session.refresh(source)
    assert source.last_attempted_at is not None


# --- Active sources for the worker -----------------------------------------------------------


@pytest.fixture
def only_ours(session: Session) -> None:
    """Deactivate the seeded sources (rolled back) so tests see only their own."""
    session.execute(text("UPDATE sources SET is_active = false"))


@pytest.mark.usefixtures("only_ours")
def test_only_active_sources_are_returned_in_id_order(session: Session) -> None:
    first = make_source(session, name="Zeta", etag='"e"', last_modified="lm")
    make_source(session, name="Inactive", is_active=False)
    last = make_source(session, name="Alpha")

    sources = source_repository.list_active_for_ingestion(session)

    assert sources == [
        IngestionSource(
            id=first.id,
            name="Zeta",
            feed_url=first.feed_url,
            category_id=1,
            etag='"e"',
            last_modified="lm",
        ),
        IngestionSource(
            id=last.id,
            name="Alpha",
            feed_url=last.feed_url,
            category_id=1,
            etag=None,
            last_modified=None,
        ),
    ]
    assert [s.id for s in sources] == sorted(s.id for s in sources)  # id, not name


@pytest.mark.usefixtures("only_ours")
def test_no_active_sources_gives_an_empty_list(session: Session) -> None:
    make_source(session, is_active=False)

    assert source_repository.list_active_for_ingestion(session) == []


@pytest.mark.usefixtures("only_ours")
def test_a_reactivated_source_is_selected_again(session: Session) -> None:
    source = make_source(session, is_active=False)
    assert source_repository.list_active_for_ingestion(session) == []

    session.execute(
        text("UPDATE sources SET is_active = true WHERE id = :id"), {"id": source.id}
    )

    assert [s.id for s in source_repository.list_active_for_ingestion(session)] == [
        source.id
    ]


@pytest.mark.usefixtures("only_ours")
def test_worker_query_is_a_single_unpaginated_select(
    session: Session, test_db: Connection
) -> None:
    for _ in range(30):  # more than any catalog page
        make_source(session)
    sent: list[str] = []
    event.listen(
        test_db, "before_cursor_execute", lambda c, cur, stmt, *args: sent.append(stmt)
    )

    sources = source_repository.list_active_for_ingestion(session)

    assert len(sources) == 30
    assert len(sent) == 1
    assert "LIMIT" not in sent[0].upper()
    assert "user_sources" not in sent[0]  # not the catalog's follow lookup


@pytest.mark.usefixtures("only_ours")
def test_snapshots_stay_usable_after_the_session_expires_its_objects(
    session: Session, test_db: Connection
) -> None:
    source = make_source(session, etag='"e"')
    expected_feed_url = source.feed_url
    (snapshot,) = source_repository.list_active_for_ingestion(session)
    sent: list[str] = []
    event.listen(
        test_db, "before_cursor_execute", lambda c, cur, stmt, *args: sent.append(stmt)
    )

    session.expire_all()  # what a service commit does to loaded ORM objects

    assert (snapshot.feed_url, snapshot.etag, snapshot.category_id) == (
        expected_feed_url,
        '"e"',
        1,
    )
    assert sent == []  # plain values: no refresh queries


def test_existing_catalog_queries_are_unchanged_by_the_worker_query(
    session: Session,
) -> None:
    source = make_source(session, name="Catalog check")

    page = source_repository.list_active(session, user_id=0, limit=1000, offset=0)

    assert source.id in {item.id for item, _followed in page}
    assert source_repository.count_active(session) >= 1
