"""``/feed?sort=recommended`` (the default) against real PostgreSQL (opt-in).

feedmind_test only. Everything runs inside the ``test_db`` fixture's
always-rolled-back transaction; setup helpers commit, which only releases the
session's SAVEPOINT. Existing articles are deleted and the seeded sources
deactivated first (rolled back too), so each test controls its articles. The
seeded categories are used as they are.

Dates are relative to the real current time, because the API ranks at the
current time.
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
from app.models import (
    Article,
    ArticleCategory,
    ArticleSource,
    Feedback,
    FeedbackType,
    Source,
    User,
    UserPreference,
    UserSource,
)
from app.recommendation.index_cache import TfidfIndexCache
from app.repositories import article_read as article_read_repository
from app.services import recommendation as recommendation_service

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("isolated_env")]

FEED = "/api/v1/feed"
TECH, AI, SCIENCE, SPORTS = 1, 3, 5, 8
NOW = datetime.now(UTC)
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


@pytest.fixture
def reader(session: Session) -> User:
    return make_user(session)


@pytest.fixture
def source(session: Session, reader: User) -> Source:
    """A source the reader follows."""
    followed = make_source(session)
    follow(session, reader, followed)
    return followed


# --- Builders ---------------------------------------------------------------------------


def make_user(session: Session) -> User:
    token = next(_sequence)
    user = User(
        name=f"Reader {token}",
        email=f"feed-recommended-{token}@example.com",
        password_hash="not-a-real-hash",
    )
    session.add(user)
    session.commit()
    return user


def make_source(session: Session) -> Source:
    token = next(_sequence)
    source = Source(
        name=f"Source {token}",
        feed_url=f"https://feeds.example.com/feed-recommended/{token}/rss",
        category_id=TECH,
    )
    session.add(source)
    session.commit()
    return source


def make_article(
    session: Session,
    title: str,
    *,
    days_old: float,
    sources: tuple[Source, ...] = (),
    categories: tuple[int, ...] = (),
) -> Article:
    token = next(_sequence)
    url = f"https://news.example.com/feed-recommended/{token}"
    article = Article(
        canonical_url=url,
        original_url=url,
        title=title,
        published_at=NOW - timedelta(days=days_old),
    )
    session.add(article)
    session.flush()
    for source in sources:
        session.add(ArticleSource(article_id=article.id, source_id=source.id))
    for category_id in categories:
        session.add(ArticleCategory(article_id=article.id, category_id=category_id))
    session.commit()
    return article


def follow(session: Session, user: User, *sources: Source) -> None:
    for source in sources:
        session.add(UserSource(user_id=user.id, source_id=source.id))
    session.commit()


def prefer(session: Session, user: User, *category_ids: int) -> None:
    for category_id in category_ids:
        session.add(UserPreference(user_id=user.id, category_id=category_id))
    session.commit()


def give_feedback(
    session: Session, user: User, article: Article, kind: FeedbackType
) -> None:
    session.add(Feedback(user_id=user.id, article_id=article.id, feedback_type=kind))
    session.commit()


def auth(user: User) -> dict[str, str]:
    token = create_access_token(user.id, settings=app_settings())
    return {"Authorization": f"Bearer {token}"}


def get(client: TestClient, user: User, **params: Any) -> dict[str, Any]:
    response = client.get(FEED, params=params, headers=auth(user))
    assert response.status_code == 200, response.text
    return response.json()["data"]


def titles(page: dict[str, Any]) -> list[str]:
    return [item["title"] for item in page["items"]]


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


# --- Ranking ----------------------------------------------------------------------------


def test_the_default_feed_ranks_selected_categories_first(
    client: TestClient, session: Session, reader: User, source: Source
) -> None:
    prefer(session, reader, SPORTS)
    make_article(
        session, "Football", days_old=3, sources=(source,), categories=(SPORTS,)
    )
    make_article(session, "Chips", days_old=0, sources=(source,), categories=(TECH,))
    make_article(session, "Tennis", days_old=1, sources=(source,), categories=(SPORTS,))
    make_article(session, "Rates", days_old=2, sources=(source,))

    default = get(client, reader)

    assert titles(default) == ["Tennis", "Football", "Chips", "Rates"]
    assert default == get(client, reader, sort="recommended")
    assert titles(get(client, reader, sort="latest")) == [
        "Chips",
        "Tennis",
        "Rates",
        "Football",
    ]


def test_without_preferences_or_history_the_order_is_newest_first(
    client: TestClient, session: Session, reader: User, source: Source
) -> None:
    for days_old, title in ((2, "middle"), (0, "newest"), (5, "oldest")):
        make_article(session, title, days_old=days_old, sources=(source,))

    assert titles(get(client, reader)) == ["newest", "middle", "oldest"]
    assert get(client, reader) == get(client, reader, sort="latest")


def test_the_content_of_liked_articles_ranks_similar_ones_first(
    client: TestClient, session: Session, reader: User, source: Source
) -> None:
    elsewhere = make_source(session)  # not followed: liked there, never listed
    liked = make_article(
        session, "Quantum computing breakthrough", days_old=4, sources=(elsewhere,)
    )
    give_feedback(session, reader, liked, FeedbackType.LIKE)
    make_article(session, "Garden flowers bloom early", days_old=0, sources=(source,))
    make_article(
        session, "Quantum computing chips arrive", days_old=2, sources=(source,)
    )

    assert titles(get(client, reader)) == [
        "Quantum computing chips arrive",
        "Garden flowers bloom early",
    ]


# --- Eligibility ------------------------------------------------------------------------


def test_disliked_and_dismissed_articles_are_left_out(
    client: TestClient, session: Session, reader: User, source: Source
) -> None:
    articles = {
        title: make_article(session, title, days_old=days, sources=(source,))
        for days, title in enumerate(["kept", "liked", "disliked", "dismissed"])
    }
    give_feedback(session, reader, articles["liked"], FeedbackType.LIKE)
    give_feedback(session, reader, articles["disliked"], FeedbackType.DISLIKE)
    give_feedback(session, reader, articles["dismissed"], FeedbackType.DISMISS)

    recommended = get(client, reader)
    latest = get(client, reader, sort="latest")

    assert sorted(titles(recommended)) == ["kept", "liked"]
    assert recommended["total"] == 2
    # The chronological feed keeps disliked articles (dismissed ones never show).
    assert titles(latest) == ["kept", "liked", "disliked"]


def test_opened_articles_stay_but_come_after_unopened_ones(
    client: TestClient, session: Session, reader: User, source: Source
) -> None:
    prefer(session, reader, SPORTS)
    first = make_article(
        session, "Football", days_old=0, sources=(source,), categories=(SPORTS,)
    )
    make_article(session, "Tennis", days_old=1, sources=(source,), categories=(SPORTS,))
    make_article(session, "Rates", days_old=2, sources=(source,))
    assert titles(get(client, reader))[0] == "Football"

    opened = client.post(f"/api/v1/articles/{first.id}/open", headers=auth(reader))
    assert opened.status_code == 200, opened.text

    page = get(client, reader)
    assert titles(page) == ["Tennis", "Rates", "Football"]
    assert page["total"] == 3


def test_an_article_from_several_followed_sources_appears_once(
    client: TestClient, session: Session, reader: User, source: Source
) -> None:
    second = make_source(session)
    follow(session, reader, second)
    unfollowed = make_source(session)
    make_article(session, "shared", days_old=1, sources=(source, second))
    make_article(session, "single", days_old=2, sources=(second,))
    make_article(session, "elsewhere", days_old=0, sources=(unfollowed,))

    page = get(client, reader)

    assert titles(page) == ["shared", "single"]
    assert page["total"] == 2


# --- Pagination after ranking -----------------------------------------------------------


def test_pages_follow_the_ranking_not_the_chronology(
    client: TestClient, session: Session, reader: User, source: Source
) -> None:
    prefer(session, reader, SPORTS)
    # The preferred articles are the oldest: newest-first pages would end with them.
    for number in range(5):
        make_article(session, f"news-{number}", days_old=number, sources=(source,))
    for number in range(2):
        make_article(
            session,
            f"sport-{number}",
            days_old=10 + number,
            sources=(source,),
            categories=(SPORTS,),
        )

    full = titles(get(client, reader, limit=100))
    pages = [get(client, reader, limit=2, offset=offset) for offset in (0, 2, 4, 6)]

    assert full == ["sport-0", "sport-1", *(f"news-{n}" for n in range(5))]
    assert titles(pages[0]) == ["sport-0", "sport-1"]
    assert [title for page in pages for title in titles(page)] == full
    assert {(page["total"], page["limit"]) for page in pages} == {(7, 2)}
    assert [page["offset"] for page in pages] == [0, 2, 4, 6]


def test_filters_narrow_the_ranked_feed(
    client: TestClient, session: Session, reader: User, source: Source
) -> None:
    second = make_source(session)
    follow(session, reader, second)
    prefer(session, reader, SPORTS)
    make_article(
        session, "a-sport", days_old=3, sources=(source,), categories=(SPORTS,)
    )
    make_article(
        session, "b-sport", days_old=1, sources=(second,), categories=(SPORTS,)
    )
    read = make_article(
        session, "c-science", days_old=0, sources=(second,), categories=(SCIENCE,)
    )
    marked = client.put(f"/api/v1/articles/{read.id}/read", headers=auth(reader))
    assert marked.status_code == 204, marked.text

    assert titles(get(client, reader)) == ["b-sport", "a-sport", "c-science"]
    assert titles(get(client, reader, category_id=SPORTS)) == ["b-sport", "a-sport"]
    assert titles(get(client, reader, source_id=second.id)) == ["b-sport", "c-science"]
    assert titles(get(client, reader, is_read="true")) == ["c-science"]
    assert titles(get(client, reader, is_read="false")) == ["b-sport", "a-sport"]
    assert get(client, reader, category_id=AI)["total"] == 0


# --- TF-IDF index cache -----------------------------------------------------------------


def test_the_index_is_reused_until_it_expires(
    client: TestClient, session: Session, reader: User, source: Source
) -> None:
    clock = Clock()
    client.app.state.tfidf_index_cache = TfidfIndexCache(ttl_seconds=300, clock=clock)
    elsewhere = make_source(session)
    liked = make_article(
        session, "Quantum computing breakthrough", days_old=4, sources=(elsewhere,)
    )
    give_feedback(session, reader, liked, FeedbackType.LIKE)
    make_article(session, "Garden flowers bloom early", days_old=0, sources=(source,))
    assert titles(get(client, reader)) == ["Garden flowers bloom early"]

    # Ingested after the index was built: a candidate at once, but without a
    # vector (content similarity 0) until the index is rebuilt.
    make_article(
        session, "Quantum computing chips arrive", days_old=2, sources=(source,)
    )
    clock.now = 299
    stale = titles(get(client, reader))
    clock.now = 300
    rebuilt = titles(get(client, reader))

    assert stale == ["Garden flowers bloom early", "Quantum computing chips arrive"]
    assert rebuilt == ["Quantum computing chips arrive", "Garden flowers bloom early"]


# --- Queries ----------------------------------------------------------------------------


def test_the_query_count_does_not_grow_with_the_feed(
    client: TestClient,
    session: Session,
    test_db: Connection,
    reader: User,
    source: Source,
) -> None:
    headers = auth(reader)  # built before counting (see test_postgres_articles.py)
    make_article(session, "only", days_old=0, sources=(source,), categories=(TECH,))

    def request(limit: int) -> None:
        assert client.get(FEED, params={"limit": limit}, headers=headers).is_success

    cold = statements_during(test_db, lambda: request(1))
    warm = statements_during(test_db, lambda: request(1))
    for number in range(40):
        make_article(
            session,
            f"more-{number}",
            days_old=number + 1,
            sources=(source,),
            categories=(TECH, AI),
        )
    session.expire_all()
    large = statements_during(test_db, lambda: request(100))

    # Authentication; opens, preferences and feedback; candidates and their
    # categories; the page, its sources and its categories. The first request
    # also reads every article's text to build the index.
    assert len(warm) == len(large) == 9
    assert len(cold) == 10
    assert all(statement.upper().startswith("SELECT") for statement in cold + large)


def test_a_page_of_ids_keeps_their_order_and_skips_missing_ones(
    session: Session, test_db: Connection, reader: User, source: Source
) -> None:
    first, second, third = (
        make_article(session, title, days_old=days, sources=(source,))
        for days, title in enumerate(["first", "second", "third"])
    )

    records = article_read_repository.list_articles_by_ids(
        session, user_id=reader.id, article_ids=[third.id, 2**62, first.id, second.id]
    )
    no_ids = statements_during(
        test_db,
        lambda: article_read_repository.list_articles_by_ids(
            session, user_id=reader.id, article_ids=[]
        ),
    )

    assert [record.article.title for record in records] == ["third", "first", "second"]
    assert no_ids == []


def test_the_index_covers_every_stored_article(
    session: Session, reader: User, source: Source
) -> None:
    unfollowed = make_source(session)
    listed = make_article(session, "followed", days_old=0, sources=(source,))
    other = make_article(session, "unfollowed", days_old=0, sources=(unfollowed,))
    orphan = make_article(session, "no source", days_old=0)

    index = recommendation_service.load_index(session)

    assert index.article_ids == tuple(sorted([listed.id, other.id, orphan.id]))
    assert {"followed", "unfollowed", "source"} <= set(index.vocabulary)
