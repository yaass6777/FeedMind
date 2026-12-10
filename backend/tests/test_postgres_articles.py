"""``/articles`` and ``/feed`` against real PostgreSQL (opt-in, feedmind_test only).

Everything runs inside the ``test_db`` fixture's always-rolled-back transaction.
Existing articles are deleted and the seeded sources deactivated first (both
rolled back too), so each test controls exactly which articles exist. Setup
helpers commit, which only releases the session's SAVEPOINT.
"""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from itertools import count
from typing import Any

import pytest
from conftest import api_client, app_settings, statements_during
from fastapi.testclient import TestClient
from sqlalchemy import Connection, event, text
from sqlalchemy.orm import Session

from app.core.security import create_access_token
from app.models import (
    Article,
    ArticleCategory,
    ArticleSource,
    Bookmark,
    Feedback,
    FeedbackType,
    ReadingHistory,
    Source,
    User,
    UserSource,
)

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("isolated_env")]

ARTICLES = "/api/v1/articles"
FEED = "/api/v1/feed"
BASE = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
TECH, PROGRAMMING, AI = 1, 2, 3
_sequence = count(1)


@pytest.fixture
def session(test_db: Connection) -> Iterator[Session]:
    # Start from no articles and no active seeded sources (all rolled back).
    test_db.execute(text("DELETE FROM articles"))
    test_db.execute(text("UPDATE sources SET is_active = false"))
    with Session(bind=test_db, join_transaction_mode="create_savepoint") as session:
        yield session


@pytest.fixture
def client(session: Session) -> TestClient:
    return api_client(session, app_settings())


# --- Builders ---------------------------------------------------------------------------


def make_user(session: Session) -> User:
    token = next(_sequence)
    user = User(
        name=f"Reader {token}",
        email=f"reader-{token}@example.com",
        password_hash="not-a-real-hash",
    )
    session.add(user)
    session.commit()
    return user


def make_source(
    session: Session, name: str = "", *, category_id: int = TECH, is_active=True
) -> Source:
    token = next(_sequence)
    source = Source(
        name=name or f"Source {token}",
        feed_url=f"https://feeds.example.com/{token}/rss",
        category_id=category_id,
        is_active=is_active,
    )
    session.add(source)
    session.commit()
    return source


def make_article(
    session: Session,
    title: str,
    *,
    hours: int | None = 0,
    sources: tuple[Source, ...] = (),
    categories: tuple[int, ...] = (),
) -> Article:
    token = next(_sequence)
    url = f"https://news.example.com/{token}/{title}"
    article = Article(
        canonical_url=url,
        original_url=url + "?ref=rss",
        title=title,
        description=f"About {title}",
        author="Ada",
        published_at=None if hours is None else BASE + timedelta(hours=hours),
    )
    session.add(article)
    session.flush()
    for source in sources:
        session.add(
            ArticleSource(
                article_id=article.id, source_id=source.id, external_guid=f"g-{token}"
            )
        )
        session.flush()  # mapping ids follow the order given
    for category_id in categories:
        session.add(ArticleCategory(article_id=article.id, category_id=category_id))
    session.commit()
    return article


def follow(session: Session, user: User, *sources: Source) -> None:
    for source in sources:
        session.add(UserSource(user_id=user.id, source_id=source.id))
    session.commit()


def bookmark(session: Session, user: User, article: Article) -> None:
    session.add(Bookmark(user_id=user.id, article_id=article.id))
    session.commit()


def mark_read(session: Session, user: User, article: Article, *, read=True) -> None:
    opened = BASE + timedelta(days=1)
    session.add(
        ReadingHistory(
            user_id=user.id,
            article_id=article.id,
            first_opened_at=opened,
            last_opened_at=opened,
            is_read=read,
            read_at=opened if read else None,
        )
    )
    session.commit()


def give_feedback(
    session: Session, user: User, article: Article, kind: FeedbackType
) -> None:
    session.add(Feedback(user_id=user.id, article_id=article.id, feedback_type=kind))
    session.commit()


def auth(user: User) -> dict[str, str]:
    token = create_access_token(user.id, settings=app_settings())
    return {"Authorization": f"Bearer {token}"}


def fetch(
    client: TestClient, url: str, headers: dict[str, str], **params: Any
) -> dict[str, Any]:
    response = client.get(url, params=params, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["data"]


def get(client: TestClient, url: str, user: User, **params: Any) -> dict[str, Any]:
    return fetch(client, url, auth(user), **params)


def titles(page: dict[str, Any]) -> list[str]:
    return [item["title"] for item in page["items"]]


@pytest.fixture
def reader(session: Session) -> User:
    return make_user(session)


@pytest.fixture
def other(session: Session) -> User:
    return make_user(session)


# --- Browsing: ordering and pagination --------------------------------------------------


def test_articles_are_newest_first_with_ties_by_id_and_undated_last(
    client: TestClient, session: Session, reader: User
) -> None:
    make_article(session, "undated-old", hours=None)
    make_article(session, "noon-first", hours=0)
    make_article(session, "newest", hours=5)
    make_article(session, "noon-second", hours=0)  # same time, higher id
    make_article(session, "undated-new", hours=None)
    make_article(session, "oldest", hours=-30)

    page = get(client, ARTICLES, reader)

    assert titles(page) == [
        "newest",
        "noon-second",
        "noon-first",
        "oldest",
        "undated-new",
        "undated-old",
    ]
    assert page["total"] == 6


def test_pages_split_the_same_order_and_report_the_total(
    client: TestClient, session: Session, reader: User
) -> None:
    for hour in range(7):
        make_article(session, f"a{hour}", hours=hour)

    first = get(client, ARTICLES, reader, limit=3)
    second = get(client, ARTICLES, reader, limit=3, offset=3)
    last = get(client, ARTICLES, reader, limit=3, offset=6)
    beyond = get(client, ARTICLES, reader, limit=3, offset=20)

    assert titles(first) + titles(second) + titles(last) == [
        f"a{hour}" for hour in range(6, -1, -1)
    ]
    assert (first["limit"], first["offset"], first["total"]) == (3, 0, 7)
    assert (second["offset"], second["total"]) == (3, 7)
    assert (beyond["items"], beyond["total"]) == ([], 7)


def test_an_empty_catalog_gives_an_empty_page(client: TestClient, reader: User) -> None:
    assert get(client, ARTICLES, reader) == {
        "items": [],
        "total": 0,
        "limit": 20,
        "offset": 0,
    }


# --- Browsing: filters ------------------------------------------------------------------


def test_category_and_source_filters(
    client: TestClient, session: Session, reader: User
) -> None:
    one, two = make_source(session), make_source(session)
    make_article(session, "tech-one", hours=3, sources=(one,), categories=(TECH,))
    make_article(session, "ai-one", hours=2, sources=(one,), categories=(AI,))
    make_article(session, "tech-two", hours=1, sources=(two,), categories=(TECH, AI))
    make_article(session, "plain", hours=0)

    assert titles(get(client, ARTICLES, reader, category_id=TECH)) == [
        "tech-one",
        "tech-two",
    ]
    assert titles(get(client, ARTICLES, reader, category_id=AI)) == [
        "ai-one",
        "tech-two",
    ]
    assert titles(get(client, ARTICLES, reader, source_id=one.id)) == [
        "tech-one",
        "ai-one",
    ]
    both = get(client, ARTICLES, reader, source_id=two.id, category_id=AI)
    assert (titles(both), both["total"]) == (["tech-two"], 1)
    assert get(client, ARTICLES, reader, category_id=PROGRAMMING)["total"] == 0
    assert get(client, ARTICLES, reader, source_id=987_654_321)["total"] == 0


def test_articles_from_inactive_sources_are_still_browsable(
    client: TestClient, session: Session, reader: User
) -> None:
    retired = make_source(session, is_active=False)
    make_article(session, "archived", sources=(retired,))

    assert titles(get(client, ARTICLES, reader)) == ["archived"]
    assert titles(get(client, ARTICLES, reader, source_id=retired.id)) == ["archived"]


# --- Article shape, sources and categories ----------------------------------------------


def test_an_article_lists_all_its_sources_and_categories(
    client: TestClient, session: Session, reader: User
) -> None:
    second, first = make_source(session, "Second"), make_source(session, "First")
    article = make_article(
        session, "shared", sources=(second, first), categories=(AI, TECH)
    )

    item = get(client, f"{ARTICLES}/{article.id}", reader)

    assert item == {
        "id": article.id,
        "title": "shared",
        "description": "About shared",
        "original_url": article.original_url,
        "canonical_url": article.canonical_url,
        "author": "Ada",
        "image_url": None,
        "published_at": "2026-11-20T12:00:00Z",
        # In the order the sources first listed the article.
        "sources": [
            {"id": second.id, "name": "Second"},
            {"id": first.id, "name": "First"},
        ],
        "categories": [
            {"id": TECH, "name": "Technology", "slug": "technology"},
            {
                "id": AI,
                "name": "Artificial Intelligence",
                "slug": "artificial-intelligence",
            },
        ],
        "is_bookmarked": False,
        "is_read": False,
        "feedback": None,
    }


def test_relations_are_attached_to_the_right_articles_in_a_page(
    client: TestClient, session: Session, reader: User
) -> None:
    a, b = make_source(session, "A"), make_source(session, "B")
    make_article(session, "first", hours=2, sources=(a,), categories=(TECH,))
    make_article(session, "second", hours=1, sources=(a, b), categories=(AI,))
    make_article(session, "third", hours=0)

    items = get(client, ARTICLES, reader)["items"]

    assert [[s["name"] for s in item["sources"]] for item in items] == [
        ["A"],
        ["A", "B"],
        [],
    ]
    assert [[c["id"] for c in item["categories"]] for item in items] == [
        [TECH],
        [AI],
        [],
    ]


def test_a_missing_article_is_404(client: TestClient, reader: User) -> None:
    response = client.get(f"{ARTICLES}/987654321", headers=auth(reader))

    assert response.status_code == 404
    assert response.json() == {
        "error": {
            "code": "ARTICLE_NOT_FOUND",
            "message": "The requested article does not exist.",
        }
    }


# --- The current user's state -----------------------------------------------------------


def test_interaction_state_belongs_to_the_current_user_only(
    client: TestClient, session: Session, reader: User, other: User
) -> None:
    liked = make_article(session, "liked", hours=2)
    saved = make_article(session, "saved", hours=1)
    opened = make_article(session, "opened", hours=0)
    give_feedback(session, reader, liked, FeedbackType.LIKE)
    bookmark(session, reader, saved)
    mark_read(session, reader, saved)
    mark_read(session, reader, opened, read=False)  # opened, not marked read
    give_feedback(session, other, opened, FeedbackType.DISLIKE)

    def state(user: User) -> dict[str, tuple[bool, bool, str | None]]:
        return {
            item["title"]: (item["is_bookmarked"], item["is_read"], item["feedback"])
            for item in get(client, ARTICLES, user)["items"]
        }

    assert state(reader) == {
        "liked": (False, False, "LIKE"),
        "saved": (True, True, None),
        "opened": (False, False, None),
    }
    assert state(other) == {
        "liked": (False, False, None),
        "saved": (False, False, None),
        "opened": (False, False, "DISLIKE"),
    }
    detail = get(client, f"{ARTICLES}/{saved.id}", other)
    assert (detail["is_bookmarked"], detail["is_read"]) == (False, False)


# --- Feed -------------------------------------------------------------------------------


def test_the_feed_holds_only_articles_from_followed_sources(
    client: TestClient, session: Session, reader: User, other: User
) -> None:
    mine, theirs = make_source(session), make_source(session)
    follow(session, reader, mine)
    follow(session, other, theirs)
    make_article(session, "mine", hours=1, sources=(mine,))
    make_article(session, "theirs", hours=2, sources=(theirs,))
    make_article(session, "unlisted", hours=3)

    assert titles(get(client, FEED, reader)) == ["mine"]
    assert titles(get(client, FEED, other)) == ["theirs"]


def test_an_article_from_two_followed_sources_appears_once(
    client: TestClient, session: Session, reader: User
) -> None:
    one, two = make_source(session), make_source(session)
    follow(session, reader, one, two)
    make_article(session, "shared", hours=1, sources=(one, two))
    make_article(session, "single", hours=0, sources=(two,))

    page = get(client, FEED, reader)

    assert titles(page) == ["shared", "single"]
    assert page["total"] == 2


def test_no_follows_means_an_empty_feed(
    client: TestClient, session: Session, reader: User
) -> None:
    make_article(session, "news", sources=(make_source(session),))

    assert get(client, FEED, reader)["total"] == 0


def test_a_deactivated_source_stays_in_the_feed_while_followed(
    client: TestClient, session: Session, reader: User
) -> None:
    source = make_source(session)
    follow(session, reader, source)
    make_article(session, "before", sources=(source,))
    source.is_active = False
    session.commit()

    assert titles(get(client, FEED, reader)) == ["before"]


def test_dismissed_articles_are_left_out_but_likes_and_dislikes_stay(
    client: TestClient, session: Session, reader: User, other: User
) -> None:
    source = make_source(session)
    follow(session, reader, source)
    follow(session, other, source)
    gone = make_article(session, "dismissed", hours=3, sources=(source,))
    liked = make_article(session, "liked", hours=2, sources=(source,))
    disliked = make_article(session, "disliked", hours=1, sources=(source,))
    give_feedback(session, reader, gone, FeedbackType.DISMISS)
    give_feedback(session, reader, liked, FeedbackType.LIKE)
    give_feedback(session, reader, disliked, FeedbackType.DISLIKE)

    page = get(client, FEED, reader, sort="latest")

    assert [(i["title"], i["feedback"]) for i in page["items"]] == [
        ("liked", "LIKE"),
        ("disliked", "DISLIKE"),
    ]
    assert page["total"] == 2
    # Dismissing is personal: the other follower still sees the article.
    assert titles(get(client, FEED, other, sort="latest")) == [
        "dismissed",
        "liked",
        "disliked",
    ]
    # Browsing is not filtered by dismissals.
    assert "dismissed" in titles(get(client, ARTICLES, reader))


def test_the_feed_can_be_filtered_by_read_state(
    client: TestClient, session: Session, reader: User, other: User
) -> None:
    source = make_source(session)
    follow(session, reader, source)
    follow(session, other, source)
    read = make_article(session, "read", hours=2, sources=(source,))
    opened = make_article(session, "opened", hours=1, sources=(source,))
    make_article(session, "new", hours=0, sources=(source,))
    mark_read(session, reader, read)
    mark_read(session, reader, opened, read=False)

    def feed(user: User, **params: Any) -> dict[str, Any]:
        return get(client, FEED, user, sort="latest", **params)

    assert titles(feed(reader, is_read="true")) == ["read"]
    assert titles(feed(reader, is_read="false")) == ["opened", "new"]
    assert titles(feed(reader)) == ["read", "opened", "new"]
    # Another user's reading does not count as read for this user.
    assert feed(other, is_read="true")["total"] == 0


def test_feed_category_and_source_filters(
    client: TestClient, session: Session, reader: User
) -> None:
    one, two, unfollowed = (make_source(session) for _ in range(3))
    follow(session, reader, one, two)
    make_article(session, "one-tech", hours=2, sources=(one,), categories=(TECH,))
    make_article(session, "two-ai", hours=1, sources=(two,), categories=(AI,))
    make_article(session, "elsewhere", hours=0, sources=(unfollowed,))

    assert titles(get(client, FEED, reader, category_id=AI)) == ["two-ai"]
    assert titles(get(client, FEED, reader, source_id=one.id)) == ["one-tech"]
    # A source filter cannot widen the feed beyond followed sources.
    assert get(client, FEED, reader, source_id=unfollowed.id)["total"] == 0


def test_recommended_is_the_default_sort(
    client: TestClient, session: Session, reader: User
) -> None:
    source = make_source(session)
    follow(session, reader, source)
    make_article(session, "kept", hours=1, sources=(source,))
    disliked = make_article(session, "disliked", hours=2, sources=(source,))
    give_feedback(session, reader, disliked, FeedbackType.DISLIKE)

    # Only the recommended feed leaves disliked articles out.
    assert titles(get(client, FEED, reader)) == ["kept"]
    assert titles(get(client, FEED, reader, sort="recommended")) == ["kept"]
    assert titles(get(client, FEED, reader, sort="latest")) == ["disliked", "kept"]


# --- Query counts and read-only behaviour ----------------------------------------------


@pytest.mark.parametrize("url", [ARTICLES, FEED])
def test_a_page_costs_the_same_number_of_queries_whatever_its_size(
    client: TestClient,
    session: Session,
    test_db: Connection,
    reader: User,
    url: str,
) -> None:
    # Headers are built before counting: reading attributes of objects the
    # setup commits expired would add reload queries that are not the API's.
    headers = auth(reader)
    # The chronological feed; the recommended feed's queries are counted in
    # test_postgres_feed_recommended.py.
    sort = {"sort": "latest"} if url == FEED else {}
    sources = [make_source(session) for _ in range(3)]
    follow(session, reader, *sources)
    make_article(session, "only", sources=tuple(sources), categories=(TECH, AI))
    small = len(statements_during(test_db, lambda: fetch(client, url, headers, **sort)))

    for number in range(40):
        make_article(
            session,
            f"more-{number}",
            hours=number,
            sources=(sources[number % 3], sources[(number + 1) % 3]),
            categories=(TECH, AI),
        )
    session.expire_all()
    large_page: list[dict[str, Any]] = []
    large = len(
        statements_during(
            test_db,
            lambda: large_page.append(fetch(client, url, headers, limit=100, **sort)),
        )
    )

    assert len(large_page[0]["items"]) == 41
    # Authentication, count, page, sources batch, categories batch.
    assert small == large == 5


def test_an_empty_page_skips_the_relation_queries(
    client: TestClient, test_db: Connection, reader: User
) -> None:
    headers = auth(reader)

    calls = len(
        statements_during(test_db, lambda: fetch(client, FEED, headers, sort="latest"))
    )

    assert calls == 3  # authentication, count, page


def test_detail_queries(
    client: TestClient, session: Session, test_db: Connection, reader: User
) -> None:
    headers = auth(reader)
    article = make_article(session, "one", sources=(make_source(session),))
    url = f"{ARTICLES}/{article.id}"

    found = len(statements_during(test_db, lambda: fetch(client, url, headers)))
    missing = len(
        statements_during(
            test_db, lambda: client.get(f"{ARTICLES}/987654321", headers=headers)
        )
    )

    # Authentication, article, sources, categories; a miss stops after the article.
    assert (found, missing) == (4, 2)


def test_browsing_writes_nothing(
    client: TestClient, session: Session, test_db: Connection, reader: User
) -> None:
    source = make_source(session)
    follow(session, reader, source)
    article = make_article(session, "one", sources=(source,))
    statements: list[str] = []

    def record(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        statements.append(statement.lstrip().split()[0].upper())

    event.listen(test_db, "before_cursor_execute", record)
    try:
        get(client, ARTICLES, reader)
        get(client, f"{ARTICLES}/{article.id}", reader)
        get(client, FEED, reader)
    finally:
        event.remove(test_db, "before_cursor_execute", record)

    assert set(statements) <= {"SELECT", "SAVEPOINT", "RELEASE"}
