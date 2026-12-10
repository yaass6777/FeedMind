"""Bookmarks, opens and history, read state and feedback against real PostgreSQL.

Opt-in and feedmind_test only. Everything runs inside the ``test_db`` fixture's
always-rolled-back transaction; setup and service commits only release the
session's SAVEPOINT. Existing articles are deleted and the seeded sources
deactivated first (rolled back too), so each test controls its articles.

``now()`` is the transaction's start time and therefore constant in a test. To
check which timestamps are kept and which move on, earlier values are written
directly before the action under test.
"""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from itertools import count
from typing import Any

import pytest
from conftest import api_client, app_settings, assert_error, statements_during
from fastapi.testclient import TestClient
from sqlalchemy import Connection, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.security import create_access_token
from app.models import (
    Article,
    ArticleSource,
    Bookmark,
    Feedback,
    FeedbackType,
    ReadingHistory,
    Source,
    User,
    UserSource,
)
from app.repositories import bookmark as bookmark_repository
from app.repositories import feedback as feedback_repository
from app.repositories import reading_history as reading_history_repository
from app.services import bookmark as bookmark_service
from app.services import feedback as feedback_service
from app.services import reading as reading_service

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("isolated_env")]

API = "/api/v1"
EARLIER = datetime(2026, 1, 1, 9, 0, tzinfo=UTC)
MISSING = 987_654_321
_sequence = count(1)


@pytest.fixture
def session(test_db: Connection) -> Iterator[Session]:
    test_db.execute(text("DELETE FROM articles"))
    test_db.execute(text("UPDATE sources SET is_active = false"))
    with Session(bind=test_db, join_transaction_mode="create_savepoint") as session:
        yield session


@pytest.fixture
def client(session: Session) -> TestClient:
    return api_client(session, app_settings())


# --- Builders and helpers ---------------------------------------------------------------


def make_user(session: Session) -> User:
    token = next(_sequence)
    user = User(
        name=f"Reader {token}",
        email=f"interact-{token}@example.com",
        password_hash="not-a-real-hash",
    )
    session.add(user)
    session.commit()
    return user


def make_source(session: Session) -> Source:
    token = next(_sequence)
    source = Source(
        name=f"Source {token}",
        feed_url=f"https://feeds.example.com/{token}/rss",
        category_id=1,
    )
    session.add(source)
    session.commit()
    return source


def make_article(
    session: Session, title: str, *, hours: int = 0, source: Source | None = None
) -> Article:
    token = next(_sequence)
    url = f"https://news.example.com/{token}/{title}"
    article = Article(
        canonical_url=url,
        original_url=url + "?ref=rss",
        title=title,
        published_at=EARLIER + timedelta(hours=hours),
    )
    session.add(article)
    session.flush()
    if source is not None:
        session.add(
            ArticleSource(
                article_id=article.id, source_id=source.id, external_guid=f"g-{token}"
            )
        )
    session.commit()
    return article


@pytest.fixture
def reader(session: Session) -> User:
    return make_user(session)


@pytest.fixture
def other(session: Session) -> User:
    return make_user(session)


@pytest.fixture
def article(session: Session) -> Article:
    return make_article(session, "story")


def auth(user: User) -> dict[str, str]:
    token = create_access_token(user.id, settings=app_settings())
    return {"Authorization": f"Bearer {token}"}


def call(client: TestClient, method: str, url: str, user: User, **kwargs: Any) -> Any:
    return client.request(method, f"{API}{url}", headers=auth(user), **kwargs)


def data(response: Any, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json()["data"]


def rows(test_db: Connection, sql: str, **params: Any) -> list[Any]:
    return list(test_db.execute(text(sql), params))


def history_row(test_db: Connection, user: User | int, article: Article | int) -> Any:
    found = rows(
        test_db,
        "SELECT * FROM reading_history WHERE user_id = :u AND article_id = :a",
        u=user if isinstance(user, int) else user.id,
        a=article if isinstance(article, int) else article.id,
    )
    assert len(found) <= 1
    return found[0] if found else None


def parse(value: str) -> datetime:
    return datetime.fromisoformat(value)  # accepts the trailing "Z"


def transaction_now(test_db: Connection) -> datetime:
    return test_db.execute(text("SELECT now()")).scalar_one()


# --- Bookmarks --------------------------------------------------------------------------


def test_bookmarking_stores_one_row_and_shows_in_article_state(
    client: TestClient, test_db: Connection, reader: User, article: Article
) -> None:
    created = data(
        call(client, "POST", f"/articles/{article.id}/bookmark", reader), 201
    )

    assert created["article_id"] == article.id
    assert parse(created["bookmarked_at"]) == transaction_now(test_db)
    assert rows(
        test_db, "SELECT user_id FROM bookmarks WHERE article_id = :a", a=article.id
    ) == [(reader.id,)]
    detail = data(call(client, "GET", f"/articles/{article.id}", reader))
    assert detail["is_bookmarked"] is True


def test_a_second_bookmark_is_a_conflict_and_adds_no_row(
    client: TestClient, test_db: Connection, reader: User, article: Article
) -> None:
    call(client, "POST", f"/articles/{article.id}/bookmark", reader)

    response = call(client, "POST", f"/articles/{article.id}/bookmark", reader)

    assert_error(response, 409, "ALREADY_BOOKMARKED")
    assert (
        len(rows(test_db, "SELECT 1 FROM bookmarks WHERE user_id = :u", u=reader.id))
        == 1
    )


def test_a_bookmark_inserted_concurrently_is_reported_not_raised(
    session: Session, reader: User, article: Article
) -> None:
    # What the loser of a race sees once the winner committed: the conflict is
    # absorbed by ON CONFLICT DO NOTHING instead of a unique-violation error.
    session.add(Bookmark(user_id=reader.id, article_id=article.id))
    session.flush()

    assert (
        bookmark_repository.add(session, user_id=reader.id, article_id=article.id)
        is None
    )
    with pytest.raises(bookmark_service.AlreadyBookmarkedError):
        bookmark_service.add_bookmark(session, user_id=reader.id, article_id=article.id)


def test_removing_a_bookmark_and_removing_it_again(
    client: TestClient, test_db: Connection, reader: User, article: Article
) -> None:
    call(client, "POST", f"/articles/{article.id}/bookmark", reader)

    removed = call(client, "DELETE", f"/articles/{article.id}/bookmark", reader)
    again = call(client, "DELETE", f"/articles/{article.id}/bookmark", reader)

    assert (removed.status_code, removed.content) == (204, b"")
    assert_error(again, 404, "NOT_BOOKMARKED")
    assert (
        rows(test_db, "SELECT 1 FROM bookmarks WHERE user_id = :u", u=reader.id) == []
    )
    assert rows(test_db, "SELECT 1 FROM articles WHERE id = :a", a=article.id)


@pytest.mark.parametrize("method", ["POST", "DELETE"])
def test_bookmarking_a_missing_article_is_404(
    client: TestClient, reader: User, method: str
) -> None:
    response = call(client, method, f"/articles/{MISSING}/bookmark", reader)

    assert_error(response, 404, "ARTICLE_NOT_FOUND")


def test_bookmarks_belong_to_their_user(
    client: TestClient,
    session: Session,
    test_db: Connection,
    reader: User,
    other: User,
) -> None:
    mine = make_article(session, "mine")
    shared = make_article(session, "shared")
    call(client, "POST", f"/articles/{mine.id}/bookmark", reader)
    call(client, "POST", f"/articles/{shared.id}/bookmark", reader)
    call(client, "POST", f"/articles/{shared.id}/bookmark", other)

    # The other user removing their bookmark leaves the reader's in place.
    call(client, "DELETE", f"/articles/{shared.id}/bookmark", other)
    # And the other user cannot remove a bookmark only the reader has.
    assert_error(
        call(client, "DELETE", f"/articles/{mine.id}/bookmark", other),
        404,
        "NOT_BOOKMARKED",
    )

    assert data(call(client, "GET", "/users/me/bookmarks", other))["total"] == 0
    mine_listed = data(call(client, "GET", "/users/me/bookmarks", reader))
    assert mine_listed["total"] == 2
    assert {item["title"] for item in mine_listed["items"]} == {"mine", "shared"}
    other_view = data(call(client, "GET", f"/articles/{shared.id}", other))
    assert other_view["is_bookmarked"] is False


def test_bookmarks_are_listed_newest_first_with_ties_by_id(
    client: TestClient, session: Session, reader: User
) -> None:
    a, b, c, d = (make_article(session, name) for name in "abcd")
    for target, at in ((a, 1), (b, 3), (c, 2), (d, 3)):
        session.add(
            Bookmark(
                user_id=reader.id,
                article_id=target.id,
                created_at=EARLIER + timedelta(hours=at),
            )
        )
        session.flush()
    session.commit()

    page = data(call(client, "GET", "/users/me/bookmarks", reader))
    second = data(
        call(
            client,
            "GET",
            "/users/me/bookmarks",
            reader,
            params={"limit": 2, "offset": 2},
        )
    )

    assert [item["title"] for item in page["items"]] == ["d", "b", "c", "a"]
    assert page["items"][0]["bookmarked_at"] == "2026-01-01T12:00:00Z"
    assert all(item["is_bookmarked"] for item in page["items"])
    assert ([item["title"] for item in second["items"]], second["total"]) == (
        ["c", "a"],
        4,
    )


def test_bookmarking_locks_the_article_for_key_share(
    client: TestClient, test_db: Connection, reader: User, article: Article
) -> None:
    headers = auth(reader)
    url = f"{API}/articles/{article.id}/bookmark"

    statements = statements_during(test_db, lambda: client.post(url, headers=headers))

    assert len(statements) == 3  # authentication, article lock, insert
    assert statements[1].endswith("FOR KEY SHARE")
    assert statements[2].startswith("INSERT INTO bookmarks")
    assert (
        "ON CONFLICT ON CONSTRAINT uq_bookmarks_user_id_article_id DO NOTHING"
        in (statements[2])
    )


# --- Opening articles -------------------------------------------------------------------


def test_the_first_open_sets_both_timestamps_and_returns_the_url(
    client: TestClient, test_db: Connection, reader: User, article: Article
) -> None:
    opened = data(call(client, "POST", f"/articles/{article.id}/open", reader))

    now = transaction_now(test_db)
    assert opened == {
        "article_id": article.id,
        "original_url": article.original_url,
        "first_opened_at": opened["first_opened_at"],
        "last_opened_at": opened["first_opened_at"],
    }
    assert parse(opened["first_opened_at"]) == now
    row = history_row(test_db, reader, article)
    assert (row.first_opened_at, row.last_opened_at) == (now, now)
    assert (row.is_read, row.read_at) == (False, None)  # opening is not reading


def test_a_later_open_keeps_the_first_and_moves_the_last(
    client: TestClient,
    session: Session,
    test_db: Connection,
    reader: User,
    article: Article,
) -> None:
    session.add(
        ReadingHistory(
            user_id=reader.id,
            article_id=article.id,
            first_opened_at=EARLIER,
            last_opened_at=EARLIER + timedelta(days=1),
            is_read=True,
            read_at=EARLIER,
        )
    )
    session.commit()

    opened = data(call(client, "POST", f"/articles/{article.id}/open", reader))

    now = transaction_now(test_db)
    assert parse(opened["first_opened_at"]) == EARLIER
    assert parse(opened["last_opened_at"]) == now
    row = history_row(test_db, reader, article)
    assert (row.first_opened_at, row.last_opened_at) == (EARLIER, now)
    assert (row.is_read, row.read_at) == (True, EARLIER)  # read state untouched
    assert len(rows(test_db, "SELECT 1 FROM reading_history")) == 1


def test_repeated_opens_never_add_rows(
    client: TestClient, test_db: Connection, reader: User, article: Article
) -> None:
    for _ in range(3):
        data(call(client, "POST", f"/articles/{article.id}/open", reader))

    assert len(rows(test_db, "SELECT 1 FROM reading_history")) == 1


def test_an_open_never_moves_the_last_open_backwards(
    session: Session, test_db: Connection, reader: User, article: Article
) -> None:
    later = transaction_now(test_db) + timedelta(hours=1)
    session.add(
        ReadingHistory(
            user_id=reader.id,
            article_id=article.id,
            first_opened_at=EARLIER,
            last_opened_at=later,
        )
    )
    session.commit()

    first, last = reading_history_repository.record_open(
        session, user_id=reader.id, article_id=article.id
    )

    assert (first, last) == (EARLIER, later)


def test_opening_an_article_only_marked_read_starts_its_history(
    client: TestClient, test_db: Connection, reader: User, article: Article
) -> None:
    call(client, "PUT", f"/articles/{article.id}/read", reader)

    data(call(client, "POST", f"/articles/{article.id}/open", reader))

    row = history_row(test_db, reader, article)
    now = transaction_now(test_db)
    assert (row.first_opened_at, row.last_opened_at) == (now, now)
    assert row.is_read is True


def test_opening_a_missing_article_is_404(client: TestClient, reader: User) -> None:
    assert_error(
        call(client, "POST", f"/articles/{MISSING}/open", reader),
        404,
        "ARTICLE_NOT_FOUND",
    )


def test_opens_are_per_user(
    client: TestClient,
    session: Session,
    test_db: Connection,
    reader: User,
    other: User,
    article: Article,
) -> None:
    session.add(
        ReadingHistory(
            user_id=other.id,
            article_id=article.id,
            first_opened_at=EARLIER,
            last_opened_at=EARLIER,
        )
    )
    session.commit()

    call(client, "POST", f"/articles/{article.id}/open", reader)

    theirs = history_row(test_db, other, article)
    assert (theirs.first_opened_at, theirs.last_opened_at) == (EARLIER, EARLIER)
    assert data(call(client, "GET", "/users/me/history", other))["total"] == 1
    assert data(call(client, "GET", "/users/me/history", reader))["total"] == 1


# --- History ----------------------------------------------------------------------------


def test_history_lists_opened_articles_only_most_recent_first(
    client: TestClient, session: Session, reader: User, other: User
) -> None:
    a, b, c, d, read_only, theirs = (
        make_article(session, name) for name in ("a", "b", "c", "d", "read", "theirs")
    )
    for target, hours in ((a, 1), (b, 5), (c, 3), (d, 5)):
        session.add(
            ReadingHistory(
                user_id=reader.id,
                article_id=target.id,
                first_opened_at=EARLIER,
                last_opened_at=EARLIER + timedelta(hours=hours),
            )
        )
        session.flush()
    session.add(
        ReadingHistory(
            user_id=reader.id,
            article_id=read_only.id,
            is_read=True,
            read_at=EARLIER,
        )
    )
    session.add(
        ReadingHistory(
            user_id=other.id,
            article_id=theirs.id,
            first_opened_at=EARLIER,
            last_opened_at=EARLIER,
        )
    )
    session.commit()
    call(client, "PUT", f"/articles/{c.id}/read", reader)

    page = data(call(client, "GET", "/users/me/history", reader))

    assert [item["title"] for item in page["items"]] == ["d", "b", "c", "a"]
    assert page["total"] == 4
    assert [item["is_read"] for item in page["items"]] == [False, False, True, False]
    assert page["items"][0]["first_opened_at"] == "2026-01-01T09:00:00Z"
    assert page["items"][0]["last_opened_at"] == "2026-01-01T14:00:00Z"
    limited = data(
        call(
            client, "GET", "/users/me/history", reader, params={"limit": 1, "offset": 3}
        )
    )
    assert ([i["title"] for i in limited["items"]], limited["total"]) == (["a"], 4)


def test_marking_read_without_opening_never_enters_history(
    client: TestClient, test_db: Connection, reader: User, article: Article
) -> None:
    response = call(client, "PUT", f"/articles/{article.id}/read", reader)

    assert (response.status_code, response.content) == (204, b"")
    row = history_row(test_db, reader, article)
    assert (row.first_opened_at, row.last_opened_at) == (None, None)
    assert row.is_read is True and row.read_at == transaction_now(test_db)
    assert data(call(client, "GET", "/users/me/history", reader)) == {
        "items": [],
        "total": 0,
        "limit": 20,
        "offset": 0,
    }


# --- Read and unread --------------------------------------------------------------------


def test_marking_read_is_idempotent_and_keeps_the_first_read_time(
    client: TestClient,
    session: Session,
    test_db: Connection,
    reader: User,
    article: Article,
) -> None:
    session.add(
        ReadingHistory(
            user_id=reader.id, article_id=article.id, is_read=True, read_at=EARLIER
        )
    )
    session.commit()

    for _ in range(2):
        assert (
            call(client, "PUT", f"/articles/{article.id}/read", reader).status_code
            == 204
        )

    row = history_row(test_db, reader, article)
    assert (row.is_read, row.read_at) == (True, EARLIER)


def test_marking_unread_keeps_the_opens(
    client: TestClient,
    session: Session,
    test_db: Connection,
    reader: User,
    article: Article,
) -> None:
    session.add(
        ReadingHistory(
            user_id=reader.id,
            article_id=article.id,
            first_opened_at=EARLIER,
            last_opened_at=EARLIER,
            is_read=True,
            read_at=EARLIER,
        )
    )
    session.commit()

    for _ in range(2):  # idempotent
        response = call(client, "DELETE", f"/articles/{article.id}/read", reader)
        assert (response.status_code, response.content) == (204, b"")

    row = history_row(test_db, reader, article)
    assert (row.is_read, row.read_at) == (False, None)
    assert (row.first_opened_at, row.last_opened_at) == (EARLIER, EARLIER)
    history = data(call(client, "GET", "/users/me/history", reader))
    assert [(i["title"], i["is_read"]) for i in history["items"]] == [("story", False)]


def test_marking_unread_without_a_row_creates_nothing(
    client: TestClient, test_db: Connection, reader: User, article: Article
) -> None:
    response = call(client, "DELETE", f"/articles/{article.id}/read", reader)

    assert response.status_code == 204
    assert history_row(test_db, reader, article) is None


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
def test_read_state_of_a_missing_article_is_404(
    client: TestClient, reader: User, method: str
) -> None:
    assert_error(
        call(client, method, f"/articles/{MISSING}/read", reader),
        404,
        "ARTICLE_NOT_FOUND",
    )


def test_read_state_is_per_user_and_drives_the_feed_filter(
    client: TestClient,
    session: Session,
    test_db: Connection,
    reader: User,
    other: User,
) -> None:
    source = make_source(session)
    article = make_article(session, "followed", source=source)
    for user in (reader, other):
        session.add(UserSource(user_id=user.id, source_id=source.id))
    session.commit()
    call(client, "PUT", f"/articles/{article.id}/read", other)

    call(client, "PUT", f"/articles/{article.id}/read", reader)
    call(client, "DELETE", f"/articles/{article.id}/read", reader)

    assert history_row(test_db, other, article).is_read is True
    assert history_row(test_db, reader, article).is_read is False
    unread = data(call(client, "GET", "/feed", reader, params={"is_read": "false"}))
    read = data(call(client, "GET", "/feed", other, params={"is_read": "true"}))
    assert [i["title"] for i in unread["items"]] == ["followed"]
    assert [i["title"] for i in read["items"]] == ["followed"]


def test_the_read_state_constraints_still_hold(
    session: Session, reader: User, article: Article
) -> None:
    for broken in (
        {"is_read": True, "read_at": None},
        {"is_read": False, "read_at": EARLIER},
        {"first_opened_at": EARLIER, "last_opened_at": None},
        {"first_opened_at": EARLIER, "last_opened_at": EARLIER - timedelta(days=1)},
    ):
        with pytest.raises(IntegrityError), session.begin_nested():
            session.add(
                ReadingHistory(user_id=reader.id, article_id=article.id, **broken)
            )
            session.flush()


# --- Feedback ---------------------------------------------------------------------------


def test_feedback_is_created_then_replaced_in_the_same_row(
    client: TestClient,
    session: Session,
    test_db: Connection,
    reader: User,
    article: Article,
) -> None:
    created = data(
        call(
            client,
            "PUT",
            f"/articles/{article.id}/feedback",
            reader,
            json={"feedback_type": "LIKE"},
        )
    )
    now = transaction_now(test_db)
    assert created["feedback_type"] == "LIKE"
    assert parse(created["created_at"]) == parse(created["updated_at"]) == now
    # Pretend the like is old, so the replacement's new updated_at is visible.
    test_db.execute(
        text("UPDATE feedback SET created_at = :t, updated_at = :t"), {"t": EARLIER}
    )

    replaced = data(
        call(
            client,
            "PUT",
            f"/articles/{article.id}/feedback",
            reader,
            json={"feedback_type": "DISLIKE"},
        )
    )

    assert replaced["feedback_type"] == "DISLIKE"
    assert parse(replaced["created_at"]) == EARLIER
    assert parse(replaced["updated_at"]) == now
    stored = rows(test_db, "SELECT feedback_type, updated_at FROM feedback")
    assert stored == [("DISLIKE", now)]


def test_resubmitting_the_same_feedback_keeps_updated_at(
    client: TestClient,
    session: Session,
    test_db: Connection,
    reader: User,
    article: Article,
) -> None:
    session.add(
        Feedback(
            user_id=reader.id,
            article_id=article.id,
            feedback_type=FeedbackType.LIKE,
            created_at=EARLIER,
            updated_at=EARLIER + timedelta(hours=1),
        )
    )
    session.commit()

    result = data(
        call(
            client,
            "PUT",
            f"/articles/{article.id}/feedback",
            reader,
            json={"feedback_type": "LIKE"},
        )
    )

    assert parse(result["updated_at"]) == EARLIER + timedelta(hours=1)
    assert rows(test_db, "SELECT updated_at FROM feedback") == [
        (EARLIER + timedelta(hours=1),)
    ]


def test_feedback_upsert_absorbs_an_existing_row(
    session: Session, test_db: Connection, reader: User, article: Article
) -> None:
    # The path a concurrent second request takes: no unique-violation error.
    session.add(
        Feedback(
            user_id=reader.id, article_id=article.id, feedback_type=FeedbackType.LIKE
        )
    )
    session.flush()

    stored = feedback_repository.upsert(
        session,
        user_id=reader.id,
        article_id=article.id,
        feedback_type=FeedbackType.DISMISS,
    )

    assert stored.feedback_type is FeedbackType.DISMISS
    assert rows(test_db, "SELECT feedback_type FROM feedback") == [("DISMISS",)]


def test_removing_feedback_and_removing_it_again(
    client: TestClient, test_db: Connection, reader: User, article: Article
) -> None:
    url = f"/articles/{article.id}/feedback"
    call(client, "PUT", url, reader, json={"feedback_type": "DISMISS"})

    removed = call(client, "DELETE", url, reader)
    again = call(client, "DELETE", url, reader)

    assert (removed.status_code, removed.content) == (204, b"")
    assert_error(again, 404, "FEEDBACK_NOT_FOUND")
    assert rows(test_db, "SELECT 1 FROM feedback") == []


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
def test_feedback_on_a_missing_article_is_404(
    client: TestClient, reader: User, method: str
) -> None:
    response = call(
        client,
        method,
        f"/articles/{MISSING}/feedback",
        reader,
        json={"feedback_type": "LIKE"},
    )

    assert_error(response, 404, "ARTICLE_NOT_FOUND")


def test_feedback_is_per_user_and_listed_latest_first(
    client: TestClient,
    session: Session,
    test_db: Connection,
    reader: User,
    other: User,
) -> None:
    a, b, c = (make_article(session, name) for name in "abc")
    for target, kind, hours in (
        (a, FeedbackType.LIKE, 1),
        (b, FeedbackType.DISMISS, 3),
        (c, FeedbackType.DISLIKE, 3),
    ):
        session.add(
            Feedback(
                user_id=reader.id,
                article_id=target.id,
                feedback_type=kind,
                updated_at=EARLIER + timedelta(hours=hours),
            )
        )
        session.flush()
    session.add(
        Feedback(user_id=other.id, article_id=a.id, feedback_type=FeedbackType.DISLIKE)
    )
    session.commit()

    call(client, "DELETE", f"/articles/{a.id}/feedback", other)

    page = data(call(client, "GET", "/users/me/feedback", reader))
    assert [(i["title"], i["feedback"]) for i in page["items"]] == [
        ("c", "DISLIKE"),
        ("b", "DISMISS"),
        ("a", "LIKE"),
    ]
    assert page["items"][0]["feedback_updated_at"] == "2026-01-01T12:00:00Z"
    assert page["total"] == 3
    assert data(call(client, "GET", "/users/me/feedback", other))["total"] == 0
    assert (
        len(rows(test_db, "SELECT 1 FROM feedback WHERE user_id = :u", u=reader.id))
        == 3
    )


def test_dismissing_hides_from_the_feed_only_and_is_undone_by_removal(
    client: TestClient, session: Session, reader: User
) -> None:
    source = make_source(session)
    session.add(UserSource(user_id=reader.id, source_id=source.id))
    session.commit()
    for name, hours in (("dismissed", 3), ("liked", 2), ("disliked", 1)):
        make_article(session, name, hours=hours, source=source)
    ids = {
        item["title"]: item["id"]
        for item in data(call(client, "GET", "/articles", reader))["items"]
    }

    def feedback(name: str, kind: str) -> None:
        url = f"/articles/{ids[name]}/feedback"
        data(call(client, "PUT", url, reader, json={"feedback_type": kind}))

    feedback("dismissed", "DISMISS")
    feedback("liked", "LIKE")
    feedback("disliked", "DISLIKE")

    latest = {"sort": "latest"}  # the recommended feed also leaves dislikes out
    feed = data(call(client, "GET", "/feed", reader, params=latest))
    assert [(i["title"], i["feedback"]) for i in feed["items"]] == [
        ("liked", "LIKE"),
        ("disliked", "DISLIKE"),
    ]
    browse = data(call(client, "GET", "/articles", reader))
    assert [i["title"] for i in browse["items"]] == ["dismissed", "liked", "disliked"]

    call(client, "DELETE", f"/articles/{ids['dismissed']}/feedback", reader)
    assert data(call(client, "GET", "/feed", reader, params=latest))["total"] == 3


@pytest.mark.parametrize(
    "body",
    [{"feedback_type": "like"}, {"feedback_type": "LOVE"}, {}, {"feedback_type": 1}],
)
def test_invalid_feedback_bodies_change_nothing(
    client: TestClient,
    test_db: Connection,
    reader: User,
    article: Article,
    body: Any,
) -> None:
    response = call(
        client, "PUT", f"/articles/{article.id}/feedback", reader, json=body
    )

    assert_error(response, 422, "VALIDATION_ERROR")
    assert rows(test_db, "SELECT 1 FROM feedback") == []


# --- Transactions -----------------------------------------------------------------------


@pytest.mark.parametrize("area", ["bookmark", "open", "read", "feedback"])
def test_a_failure_after_the_write_rolls_it_back(
    session: Session,
    test_db: Connection,
    reader: User,
    article: Article,
    monkeypatch: pytest.MonkeyPatch,
    area: str,
) -> None:
    repository, name, action, table = {
        "bookmark": (
            bookmark_repository,
            "add",
            lambda: bookmark_service.add_bookmark(
                session, user_id=user_id, article_id=article_id
            ),
            "bookmarks",
        ),
        "open": (
            reading_history_repository,
            "record_open",
            lambda: reading_service.record_open(
                session, user_id=user_id, article_id=article_id
            ),
            "reading_history",
        ),
        "read": (
            reading_history_repository,
            "mark_read",
            lambda: reading_service.mark_read(
                session, user_id=user_id, article_id=article_id
            ),
            "reading_history",
        ),
        "feedback": (
            feedback_repository,
            "upsert",
            lambda: feedback_service.set_feedback(
                session,
                user_id=user_id,
                article_id=article_id,
                feedback_type=FeedbackType.LIKE,
            ),
            "feedback",
        ),
    }[area]
    user_id, article_id = reader.id, article.id
    real = getattr(repository, name)

    def write_then_fail(*args: Any, **kwargs: Any) -> None:
        real(*args, **kwargs)
        raise RuntimeError("simulated failure after the write")

    monkeypatch.setattr(repository, name, write_then_fail)

    with pytest.raises(RuntimeError, match="simulated failure"):
        action()

    assert rows(test_db, f"SELECT 1 FROM {table}") == []


@pytest.mark.parametrize(
    ("method", "url"),
    [
        ("DELETE", "bookmark"),
        ("DELETE", "feedback"),
    ],
)
def test_a_failed_removal_leaves_other_rows_alone(
    client: TestClient,
    session: Session,
    test_db: Connection,
    reader: User,
    other: User,
    article: Article,
    method: str,
    url: str,
) -> None:
    session.add(Bookmark(user_id=other.id, article_id=article.id))
    session.add(
        Feedback(
            user_id=other.id, article_id=article.id, feedback_type=FeedbackType.LIKE
        )
    )
    session.commit()

    response = call(client, method, f"/articles/{article.id}/{url}", reader)

    assert response.status_code == 404
    assert len(rows(test_db, "SELECT 1 FROM bookmarks")) == 1
    assert len(rows(test_db, "SELECT 1 FROM feedback")) == 1


# --- Query counts -----------------------------------------------------------------------


@pytest.mark.parametrize("listing", ["bookmarks", "history", "feedback"])
def test_listings_cost_the_same_number_of_queries_whatever_their_size(
    client: TestClient,
    session: Session,
    test_db: Connection,
    reader: User,
    listing: str,
) -> None:
    headers = auth(reader)
    sources = [make_source(session) for _ in range(2)]

    def add(count_: int) -> None:
        for _ in range(count_):
            target = make_article(session, "item", source=sources[0])
            session.add(
                ArticleSource(
                    article_id=target.id,
                    source_id=sources[1].id,
                    external_guid=f"second-{target.id}",
                )
            )
            session.add(Bookmark(user_id=reader.id, article_id=target.id))
            session.add(
                ReadingHistory(
                    user_id=reader.id,
                    article_id=target.id,
                    first_opened_at=EARLIER,
                    last_opened_at=EARLIER,
                )
            )
            session.add(
                Feedback(
                    user_id=reader.id,
                    article_id=target.id,
                    feedback_type=FeedbackType.LIKE,
                )
            )
        session.commit()

    def fetch() -> None:
        response = client.get(
            f"{API}/users/me/{listing}", params={"limit": 100}, headers=headers
        )
        assert response.status_code == 200

    add(1)
    small = len(statements_during(test_db, fetch))
    add(30)
    large = len(statements_during(test_db, fetch))

    # Authentication, page, sources batch, categories batch, count.
    assert small == large == 5
