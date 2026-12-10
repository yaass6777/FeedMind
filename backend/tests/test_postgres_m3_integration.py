"""Milestone 3 cross-feature integration against real PostgreSQL.

Content discovery (M3-A) and user interactions (M3-B) together, driven through
the HTTP API: the five user workflows, the same article state on every endpoint
that shows an article, user isolation across all interactions, combined feed
filters, query counts and read-only behaviour.

Opt-in and feedmind_test only. Everything runs inside the ``test_db`` fixture's
always-rolled-back transaction; existing articles are deleted and the seeded
sources deactivated first (rolled back too).
"""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from itertools import count
from typing import Any

import pytest
from conftest import api_client, app_settings, statements_during
from fastapi.testclient import TestClient
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session

from app.core.security import create_access_token
from app.models import Article, ArticleCategory, ArticleSource, Source, User

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("isolated_env")]

API = "/api/v1"
BASE = datetime(2026, 1, 1, 9, 0, tzinfo=UTC)
TECH, PROGRAMMING, AI = 1, 2, 3
ARTICLE_FIELDS = (
    "id",
    "title",
    "description",
    "original_url",
    "canonical_url",
    "author",
    "image_url",
    "published_at",
    "sources",
    "categories",
    "is_bookmarked",
    "is_read",
    "feedback",
)
LISTINGS = ("bookmarks", "history", "feedback")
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


# --- Builders ---------------------------------------------------------------------------


class Reader:
    """A user plus a ready-made API client bound to their token."""

    def __init__(self, client: TestClient, user: User) -> None:
        self.client = client
        self.id = user.id
        token = create_access_token(user.id, settings=app_settings())
        self.headers = {"Authorization": f"Bearer {token}"}

    def request(self, method: str, url: str, **kwargs: Any) -> Any:
        return self.client.request(method, API + url, headers=self.headers, **kwargs)

    def ok(self, method: str, url: str, status: int = 200, **kwargs: Any) -> Any:
        response = self.request(method, url, **kwargs)
        assert response.status_code == status, (method, url, response.text)
        return response.json()["data"] if response.content else None

    def page(self, url: str, **params: Any) -> dict[str, Any]:
        return self.ok("GET", url, params={"limit": 100, **params})

    def titles(self, url: str, **params: Any) -> list[str]:
        return [item["title"] for item in self.page(url, **params)["items"]]


def make_user(session: Session) -> User:
    token = next(_sequence)
    user = User(
        name=f"Reader {token}",
        email=f"m3-{token}@example.com",
        password_hash="not-a-real-hash",
    )
    session.add(user)
    session.commit()
    return user


@pytest.fixture
def ada(client: TestClient, session: Session) -> Reader:
    return Reader(client, make_user(session))


@pytest.fixture
def bob(client: TestClient, session: Session) -> Reader:
    return Reader(client, make_user(session))


def make_source(session: Session, name: str, *, category_id: int = TECH) -> int:
    token = next(_sequence)
    source = Source(
        name=name,
        feed_url=f"https://feeds.example.com/{token}/rss",
        category_id=category_id,
    )
    session.add(source)
    session.commit()
    return source.id


def make_article(
    session: Session,
    title: str,
    *,
    hours: int = 0,
    sources: tuple[int, ...] = (),
    categories: tuple[int, ...] = (),
) -> int:
    token = next(_sequence)
    url = f"https://news.example.com/{token}/{title}"
    article = Article(
        canonical_url=url,
        original_url=url + "?ref=rss",
        title=title,
        published_at=BASE + timedelta(hours=hours),
    )
    session.add(article)
    session.flush()
    for source_id in sources:
        session.add(
            ArticleSource(
                article_id=article.id, source_id=source_id, external_guid=f"g-{token}"
            )
        )
        session.flush()
    for category_id in categories:
        session.add(ArticleCategory(article_id=article.id, category_id=category_id))
    session.commit()
    return article.id


def deactivate(test_db: Connection, source_id: int) -> None:
    test_db.execute(
        text("UPDATE sources SET is_active = false WHERE id = :s"), {"s": source_id}
    )


def views(reader: Reader, article_id: int) -> dict[str, dict[str, Any]]:
    """The article as each endpoint shows it to ``reader`` (where it appears)."""
    found = {"detail": reader.ok("GET", f"/articles/{article_id}")}
    for name, url in [
        ("articles", "/articles"),
        ("feed", "/feed"),
        *[(listing, f"/users/me/{listing}") for listing in LISTINGS],
    ]:
        for item in reader.page(url)["items"]:
            if item["id"] == article_id:
                found[name] = item
    return found


def consistent_state(reader: Reader, article_id: int) -> dict[str, Any]:
    """Assert every endpoint shows the same article and state; return it."""
    shown = views(reader, article_id)
    reference = {field: shown["detail"][field] for field in ARTICLE_FIELDS}
    for name, item in shown.items():
        assert {field: item[field] for field in ARTICLE_FIELDS} == reference, name
    return {**reference, "on": set(shown)}


@pytest.fixture
def world(session: Session, test_db: Connection, ada: Reader) -> dict[str, int]:
    """Two followed sources (one later deactivated), one unfollowed source, and
    articles across them; one article is listed by both followed sources."""
    wire = make_source(session, "Wire", category_id=TECH)
    blog = make_source(session, "Blog", category_id=AI)
    other = make_source(session, "Other", category_id=PROGRAMMING)
    ada.ok("POST", f"/users/me/sources/{wire}", 201)
    ada.ok("POST", f"/users/me/sources/{blog}", 201)
    ids = {
        "wire": wire,
        "blog": blog,
        "other": other,
        "both": make_article(
            session, "both", hours=4, sources=(wire, blog), categories=(TECH, AI)
        ),
        "tech": make_article(
            session, "tech", hours=3, sources=(wire,), categories=(TECH,)
        ),
        "ai": make_article(session, "ai", hours=2, sources=(blog,), categories=(AI,)),
        "elsewhere": make_article(
            session, "elsewhere", hours=1, sources=(other,), categories=(PROGRAMMING,)
        ),
    }
    deactivate(test_db, blog)  # still followed, so its articles stay in the feed
    return ids


# --- Workflow 1: feed and dismissal -----------------------------------------------------


def test_workflow_feed_and_dismissal(ada: Reader, world: dict[str, int]) -> None:
    assert ada.titles("/feed") == ["both", "tech", "ai"]  # deduplicated, followed only

    feedback = ada.ok(
        "PUT", f"/articles/{world['both']}/feedback", json={"feedback_type": "DISMISS"}
    )

    assert feedback["feedback_type"] == "DISMISS"
    assert ada.titles("/feed") == ["tech", "ai"]
    assert ada.titles("/articles") == ["both", "tech", "ai", "elsewhere"]
    detail = ada.ok("GET", f"/articles/{world['both']}")
    assert detail["feedback"] == "DISMISS"
    assert [s["name"] for s in detail["sources"]] == ["Wire", "Blog"]

    ada.ok("DELETE", f"/articles/{world['both']}/feedback", 204)
    assert ada.titles("/feed") == ["both", "tech", "ai"]


def test_likes_and_dislikes_never_hide_feed_articles(
    ada: Reader, world: dict[str, int]
) -> None:
    ada.ok("PUT", f"/articles/{world['tech']}/feedback", json={"feedback_type": "LIKE"})
    ada.ok(
        "PUT", f"/articles/{world['ai']}/feedback", json={"feedback_type": "DISLIKE"}
    )

    # The chronological feed; the recommended one leaves disliked articles out.
    feed = ada.page("/feed", sort="latest")["items"]

    assert [(i["title"], i["feedback"]) for i in feed] == [
        ("both", None),
        ("tech", "LIKE"),
        ("ai", "DISLIKE"),
    ]


# --- Workflow 2: opening and reading ----------------------------------------------------


def test_workflow_opening_and_reading(
    ada: Reader, test_db: Connection, world: dict[str, int]
) -> None:
    article = world["tech"]

    opened = ada.ok("POST", f"/articles/{article}/open")
    after_open = consistent_state(ada, article)
    ada.ok("PUT", f"/articles/{article}/read", 204)
    after_read = consistent_state(ada, article)
    ada.ok("DELETE", f"/articles/{article}/read", 204)
    after_unread = consistent_state(ada, article)

    assert opened["original_url"].endswith("tech?ref=rss")
    assert after_open["is_read"] is False and "history" in after_open["on"]
    assert after_read["is_read"] is True and "history" in after_read["on"]
    assert after_unread["is_read"] is False and "history" in after_unread["on"]
    history = ada.page("/users/me/history")["items"][0]
    assert (history["first_opened_at"], history["last_opened_at"]) == (
        opened["first_opened_at"],
        opened["last_opened_at"],
    )
    assert ada.titles("/feed", is_read="false", sort="latest") == [
        "both",
        "tech",
        "ai",
    ]


def test_marking_read_alone_never_reaches_history(
    ada: Reader, world: dict[str, int]
) -> None:
    ada.ok("PUT", f"/articles/{world['ai']}/read", 204)

    state = consistent_state(ada, world["ai"])

    assert state["is_read"] is True
    assert "history" not in state["on"]
    assert ada.titles("/feed", is_read="true") == ["ai"]


# --- Workflow 3: bookmarks --------------------------------------------------------------


def test_workflow_bookmarks(ada: Reader, world: dict[str, int]) -> None:
    article = world["elsewhere"]  # not from a followed source: bookmarks still work

    ada.ok("POST", f"/articles/{article}/bookmark", 201)
    bookmarked = consistent_state(ada, article)
    conflict = ada.request("POST", f"/articles/{article}/bookmark")
    ada.ok("DELETE", f"/articles/{article}/bookmark", 204)
    removed = consistent_state(ada, article)
    missing = ada.request("DELETE", f"/articles/{article}/bookmark")

    assert bookmarked["is_bookmarked"] is True
    assert bookmarked["on"] == {"detail", "articles", "bookmarks"}
    assert conflict.json()["error"]["code"] == "ALREADY_BOOKMARKED"
    assert removed["is_bookmarked"] is False
    assert removed["on"] == {"detail", "articles"}
    assert (missing.status_code, missing.json()["error"]["code"]) == (
        404,
        "NOT_BOOKMARKED",
    )


# --- Workflow 4: feedback replacement ---------------------------------------------------


def test_workflow_feedback_replacement(
    ada: Reader, test_db: Connection, world: dict[str, int]
) -> None:
    article = world["tech"]
    url = f"/articles/{article}/feedback"

    ada.ok("PUT", url, json={"feedback_type": "LIKE"})
    row_id = test_db.execute(text("SELECT id FROM feedback")).scalar_one()
    assert consistent_state(ada, article)["feedback"] == "LIKE"

    ada.ok("PUT", url, json={"feedback_type": "DISLIKE"})
    assert consistent_state(ada, article)["feedback"] == "DISLIKE"
    assert test_db.execute(text("SELECT id FROM feedback")).scalars().all() == [row_id]

    ada.ok("DELETE", url, 204)
    final = consistent_state(ada, article)
    assert final["feedback"] is None
    assert "feedback" not in final["on"]
    assert ada.request("DELETE", url).json()["error"]["code"] == "FEEDBACK_NOT_FOUND"


# --- Workflow 5: user isolation ---------------------------------------------------------


def test_workflow_two_users_keep_independent_state(
    ada: Reader, bob: Reader, world: dict[str, int]
) -> None:
    article = world["both"]
    bob.ok("POST", f"/users/me/sources/{world['wire']}", 201)
    bob.ok("POST", f"/articles/{article}/bookmark", 201)
    bob.ok("POST", f"/articles/{article}/open")
    bob.ok("PUT", f"/articles/{article}/read", 204)
    bob.ok("PUT", f"/articles/{article}/feedback", json={"feedback_type": "DISMISS"})
    ada.ok("PUT", f"/articles/{article}/feedback", json={"feedback_type": "LIKE"})

    ada_state = consistent_state(ada, article)
    bob_state = consistent_state(bob, article)

    assert (
        ada_state["is_bookmarked"],
        ada_state["is_read"],
        ada_state["feedback"],
    ) == (
        False,
        False,
        "LIKE",
    )
    assert ada_state["on"] == {"detail", "articles", "feed", "feedback"}
    assert (
        bob_state["is_bookmarked"],
        bob_state["is_read"],
        bob_state["feedback"],
    ) == (
        True,
        True,
        "DISMISS",
    )
    assert bob_state["on"] == {"detail", "articles", "bookmarks", "history", "feedback"}

    # Ada undoing things that are only Bob's changes nothing for Bob.
    assert ada.request("DELETE", f"/articles/{article}/bookmark").status_code == 404
    ada.ok("DELETE", f"/articles/{article}/read", 204)
    ada.ok("DELETE", f"/articles/{article}/feedback", 204)
    after = consistent_state(bob, article)
    assert (after["is_bookmarked"], after["is_read"], after["feedback"]) == (
        True,
        True,
        "DISMISS",
    )
    assert ada.page("/users/me/history")["total"] == 0
    assert ada.page("/users/me/bookmarks")["total"] == 0


def test_writes_never_touch_another_users_rows(
    ada: Reader, bob: Reader, test_db: Connection, world: dict[str, int]
) -> None:
    for article in (world["both"], world["tech"]):
        bob.ok("POST", f"/articles/{article}/bookmark", 201)
        bob.ok("POST", f"/articles/{article}/open")
        bob.ok("PUT", f"/articles/{article}/read", 204)
        bob.ok("PUT", f"/articles/{article}/feedback", json={"feedback_type": "LIKE"})
    bob.ok("PUT", "/users/me/preferences", json={"category_ids": [TECH, AI]})
    bob.ok("POST", f"/users/me/sources/{world['wire']}", 201)
    tables = (
        "bookmarks",
        "reading_history",
        "feedback",
        "user_preferences",
        "user_sources",
    )

    def bobs_rows() -> dict[str, list[Any]]:
        return {
            table: [
                tuple(row)
                for row in test_db.execute(
                    text(f"SELECT * FROM {table} WHERE user_id = :u ORDER BY id"),
                    {"u": bob.id},
                )
            ]
            for table in tables
        }

    before = bobs_rows()

    for article in (world["both"], world["tech"]):
        ada.ok("POST", f"/articles/{article}/bookmark", 201)
        ada.ok("DELETE", f"/articles/{article}/bookmark", 204)
        ada.ok("POST", f"/articles/{article}/open")
        ada.ok("PUT", f"/articles/{article}/read", 204)
        ada.ok("DELETE", f"/articles/{article}/read", 204)
        ada.ok(
            "PUT", f"/articles/{article}/feedback", json={"feedback_type": "DISMISS"}
        )
        ada.ok("DELETE", f"/articles/{article}/feedback", 204)
    ada.ok("PUT", "/users/me/preferences", json={"category_ids": [PROGRAMMING]})
    ada.ok("PUT", "/users/me/preferences", json={"category_ids": []})
    ada.ok("DELETE", f"/users/me/sources/{world['wire']}", 204)

    assert bobs_rows() == before
    assert all(before.values())


def test_ownership_cannot_be_taken_from_the_request(
    ada: Reader, bob: Reader, world: dict[str, int]
) -> None:
    bob.ok("POST", f"/articles/{world['tech']}/bookmark", 201)
    bob.ok("PUT", "/users/me/preferences", json={"category_ids": [AI]})

    # Unknown query parameters are ignored: Ada still sees only her own data.
    assert ada.page("/users/me/bookmarks", user_id=bob.id)["total"] == 0
    assert ada.ok("GET", "/users/me/preferences", params={"user_id": bob.id}) == {
        "categories": []
    }
    # Bodies naming a user are rejected outright.
    for method, url, body in [
        ("PUT", "/users/me/preferences", {"category_ids": [TECH], "user_id": bob.id}),
        (
            "PUT",
            f"/articles/{world['tech']}/feedback",
            {"feedback_type": "LIKE", "user_id": bob.id},
        ),
    ]:
        response = ada.request(method, url, json=body)
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert bob.ok("GET", "/users/me/preferences")["categories"][0]["id"] == AI


def test_a_deactivated_user_is_rejected_everywhere(
    ada: Reader, test_db: Connection, world: dict[str, int]
) -> None:
    article = world["tech"]
    endpoints = [
        ("GET", "/users/me"),
        ("GET", "/categories"),
        ("GET", "/users/me/preferences"),
        ("PUT", "/users/me/preferences"),
        ("GET", "/articles"),
        ("GET", f"/articles/{article}"),
        ("GET", "/feed"),
        ("POST", f"/articles/{article}/bookmark"),
        ("DELETE", f"/articles/{article}/bookmark"),
        ("POST", f"/articles/{article}/open"),
        ("PUT", f"/articles/{article}/read"),
        ("DELETE", f"/articles/{article}/read"),
        ("PUT", f"/articles/{article}/feedback"),
        ("DELETE", f"/articles/{article}/feedback"),
        *[("GET", f"/users/me/{listing}") for listing in LISTINGS],
    ]
    assert ada.request("GET", "/feed").status_code == 200
    test_db.execute(
        text("UPDATE users SET is_active = false WHERE id = :u"), {"u": ada.id}
    )

    for method, url in endpoints:
        response = ada.request(
            method, url, json={"category_ids": [], "feedback_type": "LIKE"}
        )
        assert response.status_code == 401, (method, url)
        assert response.json()["error"]["code"] == "UNAUTHORIZED"


def test_deleting_one_user_leaves_other_users_data_intact(
    ada: Reader, bob: Reader, test_db: Connection, world: dict[str, int]
) -> None:
    for reader in (ada, bob):
        reader.ok("POST", f"/articles/{world['tech']}/bookmark", 201)
        reader.ok("POST", f"/articles/{world['tech']}/open")
        reader.ok(
            "PUT", f"/articles/{world['tech']}/feedback", json={"feedback_type": "LIKE"}
        )
        reader.ok("PUT", "/users/me/preferences", json={"category_ids": [TECH]})

    test_db.execute(text("DELETE FROM users WHERE id = :u"), {"u": ada.id})

    for table in ("bookmarks", "reading_history", "feedback", "user_preferences"):
        owners = test_db.execute(text(f"SELECT user_id FROM {table}")).scalars().all()
        assert owners == [bob.id], table
    assert bob.page("/users/me/bookmarks")["total"] == 1
    assert (
        test_db.execute(
            text("SELECT count(*) FROM articles WHERE id = :a"), {"a": world["tech"]}
        ).scalar_one()
        == 1
    )


# --- Combined feed filters --------------------------------------------------------------


def test_feed_filters_combine(ada: Reader, world: dict[str, int]) -> None:
    ada.ok("PUT", f"/articles/{world['both']}/read", 204)

    assert ada.titles("/feed", category_id=AI) == ["both", "ai"]
    assert ada.titles("/feed", category_id=AI, is_read="false") == ["ai"]
    assert ada.titles("/feed", category_id=AI, source_id=world["wire"]) == ["both"]
    assert ada.titles(
        "/feed", category_id=TECH, source_id=world["blog"], is_read="true"
    ) == ["both"]
    assert ada.titles("/feed", source_id=world["other"]) == []  # not followed
    assert ada.page("/feed", category_id=AI, is_read="false")["total"] == 1

    # Ada has no preferences, feedback or opens, so the recommended default
    # falls back to newest first, filters included.
    assert ada.titles("/feed", category_id=AI, sort="latest") == ["both", "ai"]
    assert ada.titles("/feed", sort="latest") == ada.titles("/feed")


# --- Query counts and read-only endpoints -----------------------------------------------


def test_every_article_endpoint_has_a_fixed_query_cost(
    ada: Reader, session: Session, test_db: Connection, world: dict[str, int]
) -> None:
    def interact(article: int) -> None:
        ada.ok("POST", f"/articles/{article}/bookmark", 201)
        ada.ok("POST", f"/articles/{article}/open")
        ada.ok("PUT", f"/articles/{article}/feedback", json={"feedback_type": "LIKE"})

    def costs() -> dict[str, int]:
        urls = {
            "articles": "/articles",
            "feed": "/feed",
            "detail": f"/articles/{world['both']}",
            **{listing: f"/users/me/{listing}" for listing in LISTINGS},
        }
        # The chronological feed; the recommended feed's queries are counted in
        # test_postgres_feed_recommended.py.
        params = {"feed": {"sort": "latest"}}
        return {
            name: len(
                statements_during(
                    test_db,
                    lambda url=url, name=name: ada.ok(
                        "GET", url, params={"limit": 100, **params.get(name, {})}
                    ),
                )
            )
            for name, url in urls.items()
        }

    interact(world["both"])
    small = costs()
    for number in range(25):
        article = make_article(
            session,
            f"more-{number}",
            hours=10 + number,
            sources=(world["wire"], world["blog"]),
            categories=(TECH, AI),
        )
        interact(article)
    large = costs()

    # Authentication + count + page + sources batch + categories batch; the detail
    # has no count.
    expected = {
        "articles": 5,
        "feed": 5,
        "detail": 4,
        "bookmarks": 5,
        "history": 5,
        "feedback": 5,
    }
    assert small == large == expected


def test_read_endpoints_never_write(
    ada: Reader, test_db: Connection, world: dict[str, int]
) -> None:
    ada.ok("POST", f"/articles/{world['tech']}/bookmark", 201)
    reads = [
        "/categories",
        "/users/me/preferences",
        "/articles",
        f"/articles/{world['tech']}",
        "/feed",
        *[f"/users/me/{listing}" for listing in LISTINGS],
    ]

    statements = statements_during(
        test_db, lambda: [ada.ok("GET", url) for url in reads]
    )

    assert statements
    assert {statement.split()[0].upper() for statement in statements} == {"SELECT"}
    assert not [s for s in statements if "FOR UPDATE" in s or "FOR KEY SHARE" in s]
