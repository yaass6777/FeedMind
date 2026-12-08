"""Unit tests for bookmarks, opens/history, read state and feedback (no database).

``get_db`` is overridden with a fake session that answers the authentication
lookup and counts commits and rollbacks. The repository functions the services
use are replaced by an in-memory fake, so the real services and routes run. The
real repository statements are compiled for PostgreSQL and inspected; their
behaviour against data is covered in test_postgres_interactions.py.
"""

from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import (
    SECRET,
    FakeSession,
    api_client,
    app_settings,
    assert_error,
    auth,
    compiled,
)
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app.models import Article, FeedbackType, User
from app.repositories import article_read as article_read_repository
from app.repositories import bookmark as bookmark_repository
from app.repositories import feedback as feedback_repository
from app.repositories import reading_history as reading_history_repository
from app.repositories.article_read import ArticleRecord
from app.repositories.feedback import StoredFeedback
from app.schemas.interaction import (
    BookmarkedArticle,
    FeedbackArticle,
    HistoryArticle,
)
from app.services import bookmark as bookmark_service
from app.services import feedback as feedback_service
from app.services import reading as reading_service

pytestmark = pytest.mark.usefixtures("isolated_env")

IST = timezone(timedelta(hours=5, minutes=30))
T0 = datetime(2026, 11, 20, 17, 30, tzinfo=IST)  # 12:00 UTC
T1 = T0 + timedelta(hours=1)
URL_OF = {1: "https://news.example.com/1", 2: "https://news.example.com/2"}
MISSING = 404


def make_record(article_id: int, **state: Any) -> ArticleRecord:
    return ArticleRecord(
        article=Article(
            id=article_id,
            title=f"Article {article_id}",
            description=None,
            original_url=URL_OF.get(article_id, "https://news.example.com/x"),
            canonical_url=URL_OF.get(article_id, "https://news.example.com/x"),
            author=None,
            image_url=None,
            published_at=None,
        ),
        sources=(),
        categories=(),
        is_bookmarked=state.get("is_bookmarked", False),
        is_read=state.get("is_read", False),
        feedback=state.get("feedback"),
    )


class FakeStore:
    """In-memory interactions behind the repository functions, keyed by user."""

    def __init__(self) -> None:
        self.bookmarks: dict[tuple[int, int], datetime] = {(8, 1): T0}
        self.history: dict[tuple[int, int], dict[str, Any]] = {}
        self.feedback: dict[tuple[int, int], StoredFeedback] = {}
        self.calls: list[tuple[str, Any]] = []
        self.now = T1
        self.error: Exception | None = None

    def _call(self, name: str, *args: Any) -> None:
        self.calls.append((name, args))
        if self.error is not None:
            raise self.error

    # article_read_repository
    def lock_article(self, db: Any, *, article_id: int) -> str | None:
        self.calls.append(("lock", (article_id,)))
        return URL_OF.get(article_id)

    def list_bookmarked(self, db: Any, *, user_id: int, limit: int, offset: int):
        self._call("list_bookmarked", user_id, limit, offset)
        mine = sorted(
            ((a, at) for (u, a), at in self.bookmarks.items() if u == user_id),
            key=lambda pair: (pair[1], pair[0]),
            reverse=True,
        )
        return [
            (make_record(a, is_bookmarked=True), at)
            for a, at in mine[offset : offset + limit]
        ]

    def list_opened(self, db: Any, *, user_id: int, limit: int, offset: int):
        self._call("list_opened", user_id, limit, offset)
        mine = [
            (a, row)
            for (u, a), row in self.history.items()
            if u == user_id and row["first_opened_at"] is not None
        ]
        mine.sort(key=lambda pair: (pair[1]["last_opened_at"], pair[0]), reverse=True)
        return [
            (
                make_record(a, is_read=row["is_read"]),
                row["first_opened_at"],
                row["last_opened_at"],
            )
            for a, row in mine[offset : offset + limit]
        ]

    def list_with_feedback(self, db: Any, *, user_id: int, limit: int, offset: int):
        self._call("list_with_feedback", user_id, limit, offset)
        mine = sorted(
            ((a, f) for (u, a), f in self.feedback.items() if u == user_id),
            key=lambda pair: (pair[1].updated_at, pair[0]),
            reverse=True,
        )
        return [
            (make_record(a, feedback=f.feedback_type), f.updated_at)
            for a, f in mine[offset : offset + limit]
        ]

    # bookmark_repository
    def add(self, db: Any, *, user_id: int, article_id: int) -> datetime | None:
        self._call("bookmark_add", user_id, article_id)
        if (user_id, article_id) in self.bookmarks:
            return None
        self.bookmarks[(user_id, article_id)] = self.now
        return self.now

    def delete_bookmark(self, db: Any, *, user_id: int, article_id: int) -> bool:
        self._call("bookmark_delete", user_id, article_id)
        return self.bookmarks.pop((user_id, article_id), None) is not None

    def count_bookmarks(self, db: Any, *, user_id: int) -> int:
        self._call("bookmark_count", user_id)
        return sum(1 for u, _ in self.bookmarks if u == user_id)

    # reading_history_repository
    def _row(self, user_id: int, article_id: int) -> dict[str, Any]:
        return self.history.setdefault(
            (user_id, article_id),
            {
                "first_opened_at": None,
                "last_opened_at": None,
                "is_read": False,
                "read_at": None,
            },
        )

    def record_open(self, db: Any, *, user_id: int, article_id: int):
        self._call("record_open", user_id, article_id)
        row = self._row(user_id, article_id)
        row["first_opened_at"] = row["first_opened_at"] or self.now
        row["last_opened_at"] = max(filter(None, (row["last_opened_at"], self.now)))
        return row["first_opened_at"], row["last_opened_at"]

    def mark_read(self, db: Any, *, user_id: int, article_id: int) -> None:
        self._call("mark_read", user_id, article_id)
        row = self._row(user_id, article_id)
        row["is_read"], row["read_at"] = True, row["read_at"] or self.now

    def mark_unread(self, db: Any, *, user_id: int, article_id: int) -> bool:
        self._call("mark_unread", user_id, article_id)
        row = self.history.get((user_id, article_id))
        if row is None:
            return False
        row["is_read"], row["read_at"] = False, None
        return True

    def count_opened(self, db: Any, *, user_id: int) -> int:
        self._call("history_count", user_id)
        return sum(
            1
            for (u, _), row in self.history.items()
            if u == user_id and row["first_opened_at"] is not None
        )

    # feedback_repository
    def upsert(
        self, db: Any, *, user_id: int, article_id: int, feedback_type: FeedbackType
    ) -> StoredFeedback:
        self._call("feedback_upsert", user_id, article_id, feedback_type)
        old = self.feedback.get((user_id, article_id))
        if old is None:
            stored = StoredFeedback(feedback_type, self.now, self.now)
        elif old.feedback_type is feedback_type:
            stored = old
        else:
            stored = StoredFeedback(feedback_type, old.created_at, self.now)
        self.feedback[(user_id, article_id)] = stored
        return stored

    def delete_feedback(self, db: Any, *, user_id: int, article_id: int) -> bool:
        self._call("feedback_delete", user_id, article_id)
        return self.feedback.pop((user_id, article_id), None) is not None

    def count_feedback(self, db: Any, *, user_id: int) -> int:
        self._call("feedback_count", user_id)
        return sum(1 for u, _ in self.feedback if u == user_id)

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> FakeStore:
    fake = FakeStore()
    patches = {
        article_read_repository: {
            "lock_article": fake.lock_article,
            "list_bookmarked": fake.list_bookmarked,
            "list_opened": fake.list_opened,
            "list_with_feedback": fake.list_with_feedback,
        },
        bookmark_repository: {
            "add": fake.add,
            "delete_for_user": fake.delete_bookmark,
            "count_for_user": fake.count_bookmarks,
        },
        reading_history_repository: {
            "record_open": fake.record_open,
            "mark_read": fake.mark_read,
            "mark_unread": fake.mark_unread,
            "count_opened_for_user": fake.count_opened,
        },
        feedback_repository: {
            "upsert": fake.upsert,
            "delete_for_user": fake.delete_feedback,
            "count_for_user": fake.count_feedback,
        },
    }
    for module, functions in patches.items():
        for name, function in functions.items():
            monkeypatch.setattr(module, name, function)
    return fake


@pytest.fixture
def session() -> FakeSession:
    return FakeSession(
        User(
            id=7, name="Ada", email="a@example.com", password_hash="x", is_active=True
        ),
        User(
            id=8, name="Bob", email="b@example.com", password_hash="x", is_active=True
        ),
        User(
            id=9, name="Gone", email="g@example.com", password_hash="x", is_active=False
        ),
    )


@pytest.fixture
def client(session: FakeSession, store: FakeStore) -> TestClient:
    return api_client(session, app_settings(SECRET))


def call(
    client: TestClient, method: str, url: str, user_id: int = 7, **kwargs: Any
) -> Any:
    return client.request(method, f"/api/v1{url}", headers=auth(user_id), **kwargs)


def assert_no_content(response: Any) -> None:
    assert (response.status_code, response.content) == (204, b"")


def like(kind: str = "LIKE") -> dict[str, Any]:
    return {"json": {"feedback_type": kind}}


# --- Authentication and ids -------------------------------------------------------------

ARTICLE_ENDPOINTS = [
    ("POST", "/articles/1/bookmark"),
    ("DELETE", "/articles/1/bookmark"),
    ("POST", "/articles/1/open"),
    ("PUT", "/articles/1/read"),
    ("DELETE", "/articles/1/read"),
    ("PUT", "/articles/1/feedback"),
    ("DELETE", "/articles/1/feedback"),
]
LISTINGS = ["/users/me/bookmarks", "/users/me/history", "/users/me/feedback"]
ENDPOINTS = ARTICLE_ENDPOINTS + [("GET", url) for url in LISTINGS]


@pytest.mark.parametrize(("method", "url"), ENDPOINTS)
@pytest.mark.parametrize("credential", ["missing", "malformed", 9, 404], ids=str)
def test_every_endpoint_requires_an_active_user(
    client: TestClient,
    store: FakeStore,
    session: FakeSession,
    method: str,
    url: str,
    credential: str | int,
) -> None:
    if credential == "missing":
        headers = {}
    elif credential == "malformed":
        headers = {"Authorization": "Bearer not-a-token"}
    else:
        headers = auth(int(credential))

    response = client.request(
        method, f"/api/v1{url}", headers=headers, json={"feedback_type": "LIKE"}
    )

    assert_error(response, 401, "UNAUTHORIZED", "Could not validate credentials")
    assert store.calls == []
    assert (session.commits, session.rollbacks) == (0, 0)


@pytest.mark.parametrize(("method", "url"), ARTICLE_ENDPOINTS)
@pytest.mark.parametrize("article_id", ["0", "-3", "abc", str(2**63)])
def test_invalid_article_ids_are_rejected(
    client: TestClient,
    store: FakeStore,
    session: FakeSession,
    method: str,
    url: str,
    article_id: str,
) -> None:
    response = call(client, method, url.replace("/1/", f"/{article_id}/"), **like())

    assert_error(response, 422, "VALIDATION_ERROR")
    assert store.calls == []
    assert (session.commits, session.rollbacks) == (0, 0)


@pytest.mark.parametrize(("method", "url"), ARTICLE_ENDPOINTS)
def test_a_missing_article_is_404_and_nothing_is_kept(
    client: TestClient, store: FakeStore, session: FakeSession, method: str, url: str
) -> None:
    response = call(client, method, url.replace("/1/", f"/{MISSING}/"), **like())

    assert_error(
        response, 404, "ARTICLE_NOT_FOUND", "The requested article does not exist."
    )
    assert (session.commits, session.rollbacks) == (0, 1)
    writes = {"bookmark_add", "record_open", "mark_read", "feedback_upsert"}
    assert not writes & set(store.names())  # the lock stopped creating writes


@pytest.mark.parametrize("listing", LISTINGS)
@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 101}, {"offset": -1}])
def test_invalid_pagination_is_rejected(
    client: TestClient, store: FakeStore, listing: str, params: dict[str, int]
) -> None:
    assert_error(call(client, "GET", listing, params=params), 422, "VALIDATION_ERROR")
    assert store.calls == []


@pytest.mark.parametrize(("method", "url"), ARTICLE_ENDPOINTS)
def test_database_failures_roll_back_and_are_hidden(
    client: TestClient, store: FakeStore, session: FakeSession, method: str, url: str
) -> None:
    store.error = OperationalError("INSERT INTO secret_table", {}, None)

    response = call(client, method, url, **like())

    assert_error(response, 500, "INTERNAL_SERVER_ERROR")
    assert "secret_table" not in response.text
    assert (session.commits, session.rollbacks) == (0, 1)


# --- Bookmarks --------------------------------------------------------------------------


def test_bookmarking_locks_the_article_then_inserts_then_commits(
    client: TestClient, store: FakeStore, session: FakeSession
) -> None:
    response = call(client, "POST", "/articles/1/bookmark")

    assert response.status_code == 201
    assert response.json() == {
        "data": {"article_id": 1, "bookmarked_at": "2026-11-20T13:00:00Z"}
    }
    assert store.calls == [("lock", (1,)), ("bookmark_add", (7, 1))]
    assert (session.commits, session.rollbacks) == (1, 0)


def test_a_duplicate_bookmark_is_409(
    client: TestClient, store: FakeStore, session: FakeSession
) -> None:
    call(client, "POST", "/articles/2/bookmark")

    response = call(client, "POST", "/articles/2/bookmark")

    assert_error(
        response, 409, "ALREADY_BOOKMARKED", "You have already bookmarked this article."
    )
    assert (session.commits, session.rollbacks) == (1, 1)
    assert store.bookmarks[(7, 2)] == T1


def test_another_users_bookmark_does_not_block_mine(
    client: TestClient, store: FakeStore
) -> None:
    # User 8 already bookmarked article 1.
    assert call(client, "POST", "/articles/1/bookmark", user_id=7).status_code == 201
    assert set(store.bookmarks) == {(8, 1), (7, 1)}


def test_removing_a_bookmark_needs_no_article_lookup(
    client: TestClient, store: FakeStore, session: FakeSession
) -> None:
    assert_no_content(call(client, "DELETE", "/articles/1/bookmark", user_id=8))

    assert store.calls == [("bookmark_delete", (8, 1))]
    assert (session.commits, session.rollbacks) == (1, 0)
    assert store.bookmarks == {}


def test_removing_a_missing_bookmark_is_404_not_bookmarked(
    client: TestClient, store: FakeStore, session: FakeSession
) -> None:
    # User 7 cannot remove user 8's bookmark of article 1.
    response = call(client, "DELETE", "/articles/1/bookmark", user_id=7)

    assert_error(
        response, 404, "NOT_BOOKMARKED", "You have not bookmarked this article."
    )
    assert store.names() == ["bookmark_delete", "lock"]
    assert store.bookmarks == {(8, 1): T0}
    assert (session.commits, session.rollbacks) == (0, 1)


def test_bookmarks_are_listed_for_the_current_user_only(
    client: TestClient, store: FakeStore, session: FakeSession
) -> None:
    store.bookmarks[(7, 2)] = T1
    store.bookmarks[(7, 1)] = T0

    response = call(client, "GET", "/users/me/bookmarks", params={"limit": 5})

    assert response.status_code == 200
    page = response.json()["data"]
    assert (page["total"], page["limit"], page["offset"]) == (2, 5, 0)
    assert [(i["id"], i["bookmarked_at"]) for i in page["items"]] == [
        (2, "2026-11-20T13:00:00Z"),
        (1, "2026-11-20T12:00:00Z"),
    ]
    assert all(item["is_bookmarked"] for item in page["items"])
    assert ("list_bookmarked", (7, 5, 0)) in store.calls
    assert (session.commits, session.rollbacks, session.other_calls) == (0, 0, [])


# --- Opens and history ------------------------------------------------------------------


def test_opening_returns_the_publishers_url_and_the_opens(
    client: TestClient, store: FakeStore, session: FakeSession
) -> None:
    response = call(client, "POST", "/articles/2/open")

    assert response.status_code == 200
    assert response.json() == {
        "data": {
            "article_id": 2,
            "original_url": "https://news.example.com/2",
            "first_opened_at": "2026-11-20T13:00:00Z",
            "last_opened_at": "2026-11-20T13:00:00Z",
        }
    }
    assert store.calls == [("lock", (2,)), ("record_open", (7, 2))]
    assert (session.commits, session.rollbacks) == (1, 0)


def test_a_later_open_keeps_the_first_open(
    client: TestClient, store: FakeStore
) -> None:
    call(client, "POST", "/articles/1/open")
    store.now = T1 + timedelta(days=1)

    opened = call(client, "POST", "/articles/1/open").json()["data"]

    assert opened["first_opened_at"] == "2026-11-20T13:00:00Z"
    assert opened["last_opened_at"] == "2026-11-21T13:00:00Z"
    assert len(store.history) == 1


def test_opening_does_not_touch_read_state(
    client: TestClient, store: FakeStore
) -> None:
    call(client, "POST", "/articles/1/open")

    assert "mark_read" not in store.names()
    assert store.history[(7, 1)]["is_read"] is False


def test_history_lists_opened_articles_with_read_state(
    client: TestClient, store: FakeStore, session: FakeSession
) -> None:
    call(client, "POST", "/articles/1/open")
    call(client, "PUT", "/articles/1/read")
    call(client, "PUT", "/articles/2/read")  # read, never opened
    call(client, "POST", "/articles/2/open", user_id=8)
    session.commits = 0

    page = call(client, "GET", "/users/me/history").json()["data"]

    assert page["total"] == 1
    assert [(i["id"], i["is_read"]) for i in page["items"]] == [(1, True)]
    assert page["items"][0]["first_opened_at"] == "2026-11-20T13:00:00Z"
    assert (session.commits, session.other_calls) == (0, [])


# --- Read state -------------------------------------------------------------------------


def test_marking_read_is_idempotent_and_records_no_open(
    client: TestClient, store: FakeStore, session: FakeSession
) -> None:
    for _ in range(2):
        assert_no_content(call(client, "PUT", "/articles/1/read"))

    assert store.names() == ["lock", "mark_read", "lock", "mark_read"]
    assert store.history[(7, 1)] == {
        "first_opened_at": None,
        "last_opened_at": None,
        "is_read": True,
        "read_at": T1,
    }
    assert session.commits == 2


def test_marking_unread_keeps_opens_and_is_idempotent(
    client: TestClient, store: FakeStore, session: FakeSession
) -> None:
    call(client, "POST", "/articles/1/open")
    call(client, "PUT", "/articles/1/read")
    store.calls.clear()

    assert_no_content(call(client, "DELETE", "/articles/1/read"))
    assert_no_content(call(client, "DELETE", "/articles/1/read"))

    assert store.names() == ["mark_unread", "mark_unread"]  # no lookup needed
    assert store.history[(7, 1)]["first_opened_at"] == T1
    assert store.history[(7, 1)]["is_read"] is False


def test_marking_unread_without_a_row_checks_the_article_only(
    client: TestClient, store: FakeStore, session: FakeSession
) -> None:
    assert_no_content(call(client, "DELETE", "/articles/2/read"))

    assert store.names() == ["mark_unread", "lock"]
    assert store.history == {}
    assert (session.commits, session.rollbacks) == (1, 0)


def test_read_state_is_per_user(client: TestClient, store: FakeStore) -> None:
    call(client, "PUT", "/articles/1/read", user_id=8)

    call(client, "DELETE", "/articles/1/read", user_id=7)

    assert store.history[(8, 1)]["is_read"] is True
    assert (7, 1) not in store.history


# --- Feedback ---------------------------------------------------------------------------


def test_feedback_is_created(
    client: TestClient, store: FakeStore, session: FakeSession
) -> None:
    response = call(client, "PUT", "/articles/1/feedback", **like("DISMISS"))

    assert response.status_code == 200
    assert response.json() == {
        "data": {
            "article_id": 1,
            "feedback_type": "DISMISS",
            "created_at": "2026-11-20T13:00:00Z",
            "updated_at": "2026-11-20T13:00:00Z",
        }
    }
    assert store.calls == [
        ("lock", (1,)),
        ("feedback_upsert", (7, 1, FeedbackType.DISMISS)),
    ]
    assert (session.commits, session.rollbacks) == (1, 0)


def test_feedback_is_replaced_and_the_same_type_changes_nothing(
    client: TestClient, store: FakeStore
) -> None:
    call(client, "PUT", "/articles/1/feedback", **like("LIKE"))
    store.now = T1 + timedelta(hours=1)
    same = call(client, "PUT", "/articles/1/feedback", **like("LIKE")).json()["data"]
    store.now = T1 + timedelta(hours=2)
    changed = call(client, "PUT", "/articles/1/feedback", **like("DISLIKE")).json()[
        "data"
    ]

    assert same["updated_at"] == "2026-11-20T13:00:00Z"
    assert changed["feedback_type"] == "DISLIKE"
    assert changed["created_at"] == "2026-11-20T13:00:00Z"
    assert changed["updated_at"] == "2026-11-20T15:00:00Z"
    assert list(store.feedback) == [(7, 1)]


@pytest.mark.parametrize(
    "body",
    [
        {"feedback_type": "like"},
        {"feedback_type": "LOVE"},
        {"feedback_type": 1},
        {"feedback_type": None},
        {"feedback_type": "LIKE", "user_id": 8},
        {},
        ["LIKE"],
        "LIKE",
    ],
)
def test_invalid_feedback_bodies_are_rejected_without_echoing(
    client: TestClient, store: FakeStore, session: FakeSession, body: Any
) -> None:
    response = call(client, "PUT", "/articles/1/feedback", json=body)

    assert_error(response, 422, "VALIDATION_ERROR")
    assert "LOVE" not in response.text
    assert store.calls == []
    assert (session.commits, session.rollbacks) == (0, 0)


def test_removing_feedback(
    client: TestClient, store: FakeStore, session: FakeSession
) -> None:
    call(client, "PUT", "/articles/1/feedback", **like("DISMISS"))
    store.calls.clear()

    assert_no_content(call(client, "DELETE", "/articles/1/feedback"))

    assert store.calls == [("feedback_delete", (7, 1))]
    assert store.feedback == {}


def test_removing_missing_feedback_is_404(
    client: TestClient, store: FakeStore, session: FakeSession
) -> None:
    call(client, "PUT", "/articles/1/feedback", user_id=8, **like())

    response = call(client, "DELETE", "/articles/1/feedback", user_id=7)

    assert_error(
        response,
        404,
        "FEEDBACK_NOT_FOUND",
        "You have not given feedback on this article.",
    )
    assert (8, 1) in store.feedback


def test_feedback_is_listed_for_the_current_user_only(
    client: TestClient, store: FakeStore, session: FakeSession
) -> None:
    call(client, "PUT", "/articles/1/feedback", **like("LIKE"))
    store.now = T1 + timedelta(hours=1)
    call(client, "PUT", "/articles/2/feedback", **like("DISMISS"))
    call(client, "PUT", "/articles/1/feedback", user_id=8, **like("DISLIKE"))
    session.commits = 0

    page = call(client, "GET", "/users/me/feedback").json()["data"]

    assert page["total"] == 2
    assert [
        (i["id"], i["feedback"], i["feedback_updated_at"]) for i in page["items"]
    ] == [
        (2, "DISMISS", "2026-11-20T14:00:00Z"),
        (1, "LIKE", "2026-11-20T13:00:00Z"),
    ]
    assert (session.commits, session.rollbacks, session.other_calls) == (0, 0, [])


# --- Services own their transactions ----------------------------------------------------


@pytest.mark.parametrize(
    "action",
    [
        lambda db: bookmark_service.list_bookmarks(db, user_id=7, limit=5, offset=0),
        lambda db: reading_service.list_history(db, user_id=7, limit=5, offset=0),
        lambda db: feedback_service.list_feedback(db, user_id=7, limit=5, offset=0),
    ],
    ids=["bookmarks", "history", "feedback"],
)
def test_listings_never_commit_or_roll_back(store: FakeStore, action: Any) -> None:
    db = FakeSession()

    action(db)

    assert (db.commits, db.rollbacks, db.other_calls) == (0, 0, [])


# --- Real repository statements (compiled, not executed) --------------------------------


class Recorder:
    """Captures statements; answers with fixed results."""

    def __init__(self, rowcount: int = 1) -> None:
        self.statements: list[Any] = []
        self.rowcount = rowcount

    def scalar(self, statement: Any) -> Any:
        self.statements.append(statement)
        return T0

    def execute(self, statement: Any) -> Any:
        self.statements.append(statement)
        return SimpleNamespace(
            rowcount=self.rowcount,
            one=lambda: ("LIKE", T0, T0) if "feedback" in str(statement) else (T0, T1),
            all=list,
        )


def test_bookmark_insert_ignores_conflicts_and_returns_the_time() -> None:
    db = Recorder()

    assert bookmark_repository.add(db, user_id=7, article_id=3) == T0

    sql, params = compiled(db.statements[0])
    assert sql.startswith("INSERT INTO bookmarks (user_id, article_id)")
    assert sql.endswith(
        "ON CONFLICT ON CONSTRAINT uq_bookmarks_user_id_article_id DO NOTHING"
        " RETURNING bookmarks.created_at"
    )
    assert sorted(params.values()) == [3, 7]


@pytest.mark.parametrize(
    ("module", "table"),
    [(bookmark_repository, "bookmarks"), (feedback_repository, "feedback")],
)
def test_deletes_are_scoped_to_the_user_and_article(module: Any, table: str) -> None:
    db = Recorder(rowcount=0)

    assert module.delete_for_user(db, user_id=7, article_id=3) is False

    sql, params = compiled(db.statements[0])
    assert sql == (
        f"DELETE FROM {table} WHERE {table}.user_id = %(user_id_1)s::BIGINT"
        f" AND {table}.article_id = %(article_id_1)s::BIGINT"
    )
    assert params == {"user_id_1": 7, "article_id_1": 3}


def test_an_open_is_one_upsert_that_keeps_the_first_open() -> None:
    db = Recorder()

    assert reading_history_repository.record_open(db, user_id=7, article_id=3) == (
        T0,
        T1,
    )

    sql, params = compiled(db.statements[0])
    assert sql.startswith(
        "INSERT INTO reading_history (user_id, article_id, first_opened_at,"
        " last_opened_at) VALUES (%(user_id)s::BIGINT, %(article_id)s::BIGINT, now(),"
        " now())"
    )
    assert (
        "ON CONFLICT ON CONSTRAINT uq_reading_history_user_id_article_id DO UPDATE SET"
        " first_opened_at = coalesce(reading_history.first_opened_at,"
        " excluded.first_opened_at), last_opened_at ="
        " greatest(reading_history.last_opened_at, excluded.last_opened_at)"
    ) in sql
    assert "is_read" not in sql and "read_at" not in sql
    assert params == {"user_id": 7, "article_id": 3}


def test_marking_read_is_one_upsert_that_keeps_the_read_time() -> None:
    db = Recorder()

    reading_history_repository.mark_read(db, user_id=7, article_id=3)

    sql, params = compiled(db.statements[0])
    assert sql.startswith(
        "INSERT INTO reading_history (user_id, article_id, is_read, read_at)"
    )
    assert sql.endswith(
        "DO UPDATE SET is_read = true,"
        " read_at = coalesce(reading_history.read_at, excluded.read_at)"
        " RETURNING reading_history.id"  # added by the ORM; unused
    )
    assert "opened" not in sql
    assert params == {"user_id": 7, "article_id": 3, "is_read": True}


def test_marking_unread_only_clears_the_read_state() -> None:
    db = Recorder(rowcount=0)

    assert reading_history_repository.mark_unread(db, user_id=7, article_id=3) is False

    sql, params = compiled(db.statements[0])
    assert sql == (
        "UPDATE reading_history SET is_read=%(is_read)s,"
        " read_at=%(read_at)s::TIMESTAMP WITH TIME ZONE"
        " WHERE reading_history.user_id = %(user_id_1)s::BIGINT"
        " AND reading_history.article_id = %(article_id_1)s::BIGINT"
    )
    assert params == {
        "is_read": False,
        "read_at": None,
        "user_id_1": 7,
        "article_id_1": 3,
    }


def test_feedback_upsert_keeps_updated_at_for_the_same_type() -> None:
    db = Recorder()

    stored = feedback_repository.upsert(
        db, user_id=7, article_id=3, feedback_type=FeedbackType.LIKE
    )

    assert stored == StoredFeedback(FeedbackType.LIKE, T0, T0)
    sql, params = compiled(db.statements[0])
    assert (
        "ON CONFLICT ON CONSTRAINT uq_feedback_user_id_article_id DO UPDATE SET"
        " feedback_type = excluded.feedback_type, updated_at = CASE WHEN"
        " (feedback.feedback_type = excluded.feedback_type) THEN feedback.updated_at"
        " ELSE now() END"
    ) in sql
    assert "created_at =" not in sql
    assert params == {"user_id": 7, "article_id": 3, "feedback_type": "LIKE"}


def test_the_article_lock_is_a_key_share_lock() -> None:
    db = Recorder()

    article_read_repository.lock_article(db, article_id=3)

    sql, params = compiled(db.statements[0])
    assert sql == (
        "SELECT articles.original_url FROM articles"
        " WHERE articles.id = %(id_1)s::BIGINT FOR KEY SHARE"
    )
    assert params == {"id_1": 3}


@pytest.mark.parametrize(
    ("function", "join", "where", "order"),
    [
        (
            article_read_repository.list_bookmarked,
            "JOIN bookmarks ON bookmarks.article_id = articles.id",
            "WHERE bookmarks.user_id = %(user_id_4)s::BIGINT",
            "ORDER BY bookmarks.created_at DESC, bookmarks.id DESC",
        ),
        (
            article_read_repository.list_opened,
            "JOIN reading_history ON reading_history.article_id = articles.id",
            (
                "WHERE reading_history.user_id = %(user_id_4)s::BIGINT"
                " AND reading_history.first_opened_at IS NOT NULL"
            ),
            (
                "ORDER BY reading_history.last_opened_at DESC NULLS LAST,"
                " reading_history.id DESC"
            ),
        ),
        (
            article_read_repository.list_with_feedback,
            "JOIN feedback ON feedback.article_id = articles.id",
            "WHERE feedback.user_id = %(user_id_4)s::BIGINT",
            "ORDER BY feedback.updated_at DESC, feedback.id DESC",
        ),
    ],
    ids=["bookmarks", "history", "feedback"],
)
def test_listings_are_scoped_ordered_and_keep_the_state_subqueries(
    function: Any, join: str, where: str, order: str
) -> None:
    db = Recorder()

    assert function(db, user_id=7, limit=10, offset=20) == []

    sql, params = compiled(db.statements[0])
    assert join in sql and where in sql
    assert f"{order} LIMIT %(param_1)s::INTEGER OFFSET %(param_2)s::INTEGER" in sql
    # The state sub-queries keep their own FROM despite the outer join.
    assert "EXISTS (SELECT * FROM bookmarks WHERE" in sql
    assert "EXISTS (SELECT * FROM reading_history WHERE" in sql
    assert "(SELECT feedback.feedback_type FROM feedback WHERE" in sql
    user_params = {k: v for k, v in params.items() if k.startswith("user_id")}
    assert set(user_params.values()) == {7} and len(user_params) == 4
    assert (params["param_1"], params["param_2"]) == (10, 20)
    assert len(db.statements) == 1  # no relation queries for an empty page


def test_history_and_feedback_items_extend_the_article_representation() -> None:
    record = make_record(1)

    history = HistoryArticle.from_history(record, first_opened_at=T0, last_opened_at=T1)
    bookmark = BookmarkedArticle.from_bookmark(record, bookmarked_at=T0)
    feedback = FeedbackArticle.from_feedback(record, feedback_updated_at=T1)

    assert history.first_opened_at == datetime(2026, 11, 20, 12, tzinfo=UTC)
    assert bookmark.bookmarked_at.tzinfo is UTC
    assert feedback.feedback_updated_at.tzinfo is UTC
    for item in (history, bookmark, feedback):
        assert item.id == 1 and item.original_url == URL_OF[1]


# --- OpenAPI ----------------------------------------------------------------------------


def test_openapi_documents_the_endpoints(client: TestClient) -> None:
    paths = client.app.openapi()["paths"]
    article = "/api/v1/articles/{article_id}"
    expected = {
        (f"{article}/bookmark", "post"): {"201", "401", "404", "409", "422"},
        (f"{article}/bookmark", "delete"): {"204", "401", "404", "422"},
        (f"{article}/open", "post"): {"200", "401", "404", "422"},
        (f"{article}/read", "put"): {"204", "401", "404", "422"},
        (f"{article}/read", "delete"): {"204", "401", "404", "422"},
        (f"{article}/feedback", "put"): {"200", "401", "404", "422"},
        (f"{article}/feedback", "delete"): {"204", "401", "404", "422"},
        ("/api/v1/users/me/bookmarks", "get"): {"200", "401", "422"},
        ("/api/v1/users/me/history", "get"): {"200", "401", "422"},
        ("/api/v1/users/me/feedback", "get"): {"200", "401", "422"},
    }

    for (path, method), statuses in expected.items():
        operation = paths[path][method]
        assert set(operation["responses"]) == statuses, (path, method)
        assert operation["security"] == [{"HTTPBearer": []}]
        if "204" in statuses:
            assert "content" not in operation["responses"]["204"]
    for listing in LISTINGS:
        names = {p["name"] for p in paths[f"/api/v1{listing}"]["get"]["parameters"]}
        assert names == {"limit", "offset"}
    body = paths[f"{article}/feedback"]["put"]["requestBody"]
    assert body["required"] is True
