"""``/feed`` with ``sort=recommended`` (the default), without a database.

The data loaders are faked: the recommendation service's ``load_index``,
``load_signals`` and ``load_candidates``, and the read repository's
``list_articles_by_ids``. The real route, feed service, index cache, profile,
ranking and pagination run. Behaviour against PostgreSQL is covered in
test_postgres_feed_recommended.py.

The fake user selected Sports, opened the football transfer article (5) and
disliked article 6, so the expected ranking is: the unopened football articles
(sports and similar to the opened one; newest first), then the other unopened
articles newest first, then the opened article; the disliked one is left out.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from conftest import SECRET, FakeSession, api_client, app_settings, assert_error, auth
from fastapi.testclient import TestClient

from app.models import Article, FeedbackType, User
from app.recommendation.index_cache import TfidfIndexCache
from app.recommendation.profile import ArticleOpen, UserSignals
from app.recommendation.ranking import Candidate
from app.recommendation.vectors import ArticleDocument, TfidfIndex, build_tfidf_index
from app.repositories import article_read as article_read_repository
from app.repositories.article_read import ArticleRecord
from app.services import article as article_service
from app.services import recommendation as recommendation_service

pytestmark = pytest.mark.usefixtures("isolated_env")

FEED = "/api/v1/feed"
BASE = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
SPORTS, AI, BUSINESS = 3, 4, 5
TEXTS = {
    1: ("Football cup final decided by a penalty", SPORTS),
    2: ("Neural network training tricks", AI),
    3: ("Football league title race tightens", SPORTS),
    4: ("Central bank holds interest rates", BUSINESS),
    5: ("Football transfer window opens", SPORTS),
    6: ("Neural network chips for phones", AI),
}
RANKED = [1, 3, 2, 4, 5]  # 6 is disliked
ARTICLE_FIELDS = {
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
}


def published(article_id: int) -> datetime:
    return BASE - timedelta(hours=article_id)  # chronological order is by id


def record(article_id: int) -> ArticleRecord:
    title, _ = TEXTS[article_id]
    return ArticleRecord(
        article=Article(
            id=article_id,
            title=title,
            description=None,
            original_url=f"https://news.example.com/{article_id}",
            canonical_url=f"https://news.example.com/{article_id}",
            author=None,
            image_url=None,
            published_at=published(article_id),
        ),
        sources=(),
        categories=(),
        is_bookmarked=False,
        is_read=article_id == 5,
        feedback=FeedbackType.DISLIKE if article_id == 6 else None,
    )


class FakeLoaders:
    """Stands in for the recommendation inputs and the page lookup."""

    def __init__(self) -> None:
        self.texts = {n: title for n, (title, _) in TEXTS.items()}
        self.failures: list[Exception] = []
        self.index_builds = 0
        self.candidate_calls: list[dict[str, Any]] = []
        self.page_calls: list[list[int]] = []

    def load_index(self, db: Any) -> TfidfIndex:
        self.index_builds += 1
        if self.failures:
            raise self.failures.pop(0)
        return build_tfidf_index(
            ArticleDocument(id=n, title=title) for n, title in self.texts.items()
        )

    def load_signals(self, db: Any, *, user_id: int) -> UserSignals:
        return UserSignals(
            preferred_category_ids=frozenset({SPORTS}),
            feedback={6: FeedbackType.DISLIKE},
            opens=(ArticleOpen(article_id=5, opened_at=BASE),),
            article_categories={5: frozenset({SPORTS})},
        )

    def load_candidates(self, db: Any, **kwargs: Any) -> list[Candidate]:
        self.candidate_calls.append(kwargs)
        return [
            Candidate(
                article_id=n,
                published_at=published(n),
                category_ids=frozenset({category}),
            )
            for n, (_, category) in TEXTS.items()
        ]

    def list_articles_by_ids(
        self, db: Any, *, user_id: int, article_ids: list[int]
    ) -> list[ArticleRecord]:
        self.page_calls.append(list(article_ids))
        return [record(n) for n in article_ids]


def fail(*args: Any, **kwargs: Any) -> None:
    raise AssertionError("the chronological queries must not be used")


@pytest.fixture
def loaders(monkeypatch: pytest.MonkeyPatch) -> FakeLoaders:
    fake = FakeLoaders()
    for name in ("load_index", "load_signals", "load_candidates"):
        monkeypatch.setattr(recommendation_service, name, getattr(fake, name))
    monkeypatch.setattr(
        article_read_repository, "list_articles_by_ids", fake.list_articles_by_ids
    )
    monkeypatch.setattr(article_read_repository, "count_articles", fail)
    monkeypatch.setattr(article_read_repository, "list_articles", fail)
    return fake


@pytest.fixture
def session() -> FakeSession:
    return FakeSession(
        User(
            id=7, name="Ada", email="ada@example.com", password_hash="x", is_active=True
        )
    )


@pytest.fixture
def client(session: FakeSession, loaders: FakeLoaders) -> TestClient:
    return api_client(session, app_settings(SECRET))


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(client: TestClient) -> Clock:
    """Replace the app's cache with one driven by a fake clock."""
    fake = Clock()
    client.app.state.tfidf_index_cache = TfidfIndexCache(ttl_seconds=300, clock=fake)
    return fake


def feed(client: TestClient, **params: Any) -> dict[str, Any]:
    response = client.get(FEED, params=params, headers=auth())
    assert response.status_code == 200, response.text
    return response.json()["data"]


def ids(page: dict[str, Any]) -> list[int]:
    return [item["id"] for item in page["items"]]


# --- Default sort and ranking ------------------------------------------------------------


def test_the_default_feed_is_ranked(client: TestClient, loaders: FakeLoaders) -> None:
    page = feed(client)

    assert ids(page) == RANKED
    assert page["total"] == 5
    assert feed(client, sort="recommended") == page


def test_disliked_articles_are_excluded_and_opened_ones_come_last(
    client: TestClient,
) -> None:
    ranked = ids(feed(client))

    assert 6 not in ranked
    assert ranked[-1] == 5  # the only opened article, though it is preferred


def test_the_response_keeps_the_feed_structure(client: TestClient) -> None:
    response = client.get(FEED, params={"limit": 2}, headers=auth())

    body = response.json()
    assert list(body) == ["data"]
    assert set(body["data"]) == {"items", "total", "limit", "offset"}
    assert (body["data"]["limit"], body["data"]["offset"]) == (2, 0)
    for item in body["data"]["items"]:
        assert set(item) == ARTICLE_FIELDS


# --- Pagination after ranking ------------------------------------------------------------


def test_pages_are_cut_from_the_full_ranking(
    client: TestClient, loaders: FakeLoaders
) -> None:
    pages = [feed(client, limit=2, offset=offset) for offset in (0, 2, 4)]

    assert [ids(page) for page in pages] == [[1, 3], [2, 4], [5]]
    assert [page["total"] for page in pages] == [5, 5, 5]
    # Article 3 is third chronologically, but its rank puts it on page one.
    assert loaders.page_calls == [[1, 3], [2, 4], [5]]  # only the page is loaded


def test_candidates_are_loaded_without_a_page_limit(
    client: TestClient, loaders: FakeLoaders
) -> None:
    assert ids(feed(client, limit=1, offset=3)) == [RANKED[3]]

    (call,) = loaders.candidate_calls
    assert "limit" not in call and "offset" not in call


def test_an_offset_past_the_end_gives_an_empty_page(
    client: TestClient, loaders: FakeLoaders
) -> None:
    page = feed(client, offset=50)

    assert (ids(page), page["total"], page["offset"]) == ([], 5, 50)
    assert loaders.page_calls == [[]]


# --- Filters ----------------------------------------------------------------------------


def test_filters_narrow_the_candidates(
    client: TestClient, loaders: FakeLoaders
) -> None:
    feed(client, category_id=3, source_id=8, is_read="false")
    feed(client)

    assert loaders.candidate_calls == [
        {"user_id": 7, "category_id": 3, "source_id": 8, "is_read": False},
        {"user_id": 7, "category_id": None, "source_id": None, "is_read": None},
    ]


# --- Index cache -------------------------------------------------------------------------


def test_the_index_is_built_once_and_reused(
    client: TestClient, loaders: FakeLoaders, clock: Clock
) -> None:
    for _ in range(3):
        feed(client)

    assert loaders.index_builds == 1


def test_the_index_is_rebuilt_after_it_expires(
    client: TestClient, loaders: FakeLoaders, clock: Clock
) -> None:
    feed(client)
    clock.now = 299
    feed(client)
    assert loaders.index_builds == 1

    clock.now = 300
    feed(client)

    assert loaders.index_builds == 2


def test_a_failed_rebuild_keeps_serving_the_previous_index(
    client: TestClient, loaders: FakeLoaders, clock: Clock
) -> None:
    first = feed(client)
    clock.now = 300
    loaders.failures.append(RuntimeError("boom"))

    assert feed(client) == first
    assert loaders.index_builds == 2
    clock.now = 301
    feed(client)
    assert loaders.index_builds == 2  # the next attempt waits one TTL


def test_a_failed_first_build_is_a_server_error_and_is_retried(
    client: TestClient, loaders: FakeLoaders, clock: Clock
) -> None:
    loaders.failures.append(RuntimeError("boom"))

    response = client.get(FEED, headers=auth())

    assert_error(response, 500, "INTERNAL_SERVER_ERROR")
    assert "boom" not in response.text
    assert ids(feed(client)) == RANKED
    assert loaders.index_builds == 2


def test_latest_does_not_touch_the_index(
    client: TestClient, loaders: FakeLoaders, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(article_read_repository, "count_articles", lambda *a, **k: 0)
    monkeypatch.setattr(article_read_repository, "list_articles", lambda *a, **k: [])

    assert feed(client, sort="latest") == {
        "items": [],
        "total": 0,
        "limit": 20,
        "offset": 0,
    }
    assert (loaders.index_builds, loaders.candidate_calls) == (0, [])


# --- Authentication and transactions -----------------------------------------------------


def test_the_recommended_feed_requires_authentication(
    client: TestClient, loaders: FakeLoaders
) -> None:
    response = client.get(FEED)

    assert_error(response, 401, "UNAUTHORIZED", "Could not validate credentials")
    assert (loaders.index_builds, loaders.candidate_calls) == (0, [])


def test_the_recommended_feed_is_read_only(
    client: TestClient, session: FakeSession
) -> None:
    feed(client)

    assert (session.commits, session.rollbacks, session.other_calls) == (0, 0, [])


def test_the_service_ranks_before_cutting_the_page(loaders: FakeLoaders) -> None:
    session = FakeSession()

    result = article_service.get_recommended_feed(
        session,
        user_id=7,
        index_cache=TfidfIndexCache(ttl_seconds=300),
        category_id=None,
        source_id=None,
        is_read=None,
        limit=3,
        offset=1,
        now=BASE,
    )

    assert [r.article.id for r in result.items] == RANKED[1:4]
    assert result.total == len(RANKED)
    assert (session.commits, session.rollbacks, session.other_calls) == (0, 0, [])
