"""Unit tests for ``/articles`` and ``/feed`` (no database needed).

``get_db`` is overridden with a fake session that answers the authentication
lookup and records any other use. The read repository's query functions are
replaced by fakes (its condition builders stay real), so the real services and
routes run. The real statements are compiled for PostgreSQL and inspected; their
behaviour against data is covered in test_postgres_articles.py.
"""

from datetime import datetime, timedelta, timezone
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

from app.models import Article, Category, FeedbackType, Source, User
from app.repositories import article_read as article_read_repository
from app.repositories.article_read import ArticleRecord
from app.schemas.article import ArticlePublic
from app.services import article as article_service
from app.services.pagination import ResultPage

pytestmark = pytest.mark.usefixtures("isolated_env")

ARTICLES = "/api/v1/articles"
FEED = "/api/v1/feed"
IST = timezone(timedelta(hours=5, minutes=30))
TECH = Category(id=1, name="Technology", slug="technology")
AI = Category(id=3, name="AI", slug="artificial-intelligence")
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


def make_record(
    article_id: int,
    *,
    published_at: datetime | None = datetime(2026, 11, 20, 17, 30, tzinfo=IST),
    sources: tuple[Source, ...] = (),
    categories: tuple[Category, ...] = (),
    is_bookmarked: bool = False,
    is_read: bool = False,
    feedback: FeedbackType | None = None,
) -> ArticleRecord:
    return ArticleRecord(
        article=Article(
            id=article_id,
            title=f"Article {article_id}",
            description="Summary",
            original_url=f"https://news.example.com/{article_id}?utm=rss",
            canonical_url=f"https://news.example.com/{article_id}",
            author="Ada",
            image_url=None,
            published_at=published_at,
            ingested_at=datetime(2001, 2, 3, tzinfo=IST),  # internal, never shown
        ),
        sources=sources,
        categories=categories,
        is_bookmarked=is_bookmarked,
        is_read=is_read,
        feedback=feedback,
    )


class FakeStore:
    """Stands in for the read repository's query functions."""

    def __init__(self) -> None:
        self.records = [make_record(2), make_record(1, published_at=None)]
        self.total = 2
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def count_articles(self, db: Any, *, conditions: list) -> int:
        self.calls.append(("count", {"conditions": conditions}))
        return self.total

    def list_articles(
        self, db: Any, *, user_id: int, conditions: list, limit: int, offset: int
    ) -> list[ArticleRecord]:
        self.calls.append(
            (
                "list",
                {
                    "user_id": user_id,
                    "conditions": conditions,
                    "limit": limit,
                    "offset": offset,
                },
            )
        )
        return self.records[offset : offset + limit]

    def get_article(
        self, db: Any, *, user_id: int, article_id: int
    ) -> ArticleRecord | None:
        self.calls.append(("get", {"user_id": user_id, "article_id": article_id}))
        return next((r for r in self.records if r.article.id == article_id), None)


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> FakeStore:
    fake = FakeStore()
    for name in ("count_articles", "list_articles", "get_article"):
        monkeypatch.setattr(article_read_repository, name, getattr(fake, name))
    return fake


@pytest.fixture
def session() -> FakeSession:
    return FakeSession(
        User(
            id=7, name="Ada", email="ada@example.com", password_hash="x", is_active=True
        ),
        User(
            id=9, name="Gone", email="g@example.com", password_hash="x", is_active=False
        ),
    )


@pytest.fixture
def client(session: FakeSession, store: FakeStore) -> TestClient:
    return api_client(session, app_settings(SECRET))


def where_sql(conditions: list) -> tuple[str, dict[str, Any]]:
    return compiled(article_read_repository.count_statement(conditions))


# --- Authentication ---------------------------------------------------------------------

ENDPOINTS = [ARTICLES, f"{ARTICLES}/1", FEED]


@pytest.mark.parametrize("url", ENDPOINTS)
@pytest.mark.parametrize("credential", ["missing", "malformed", 9, 404], ids=str)
def test_every_endpoint_requires_an_active_user(
    client: TestClient, store: FakeStore, url: str, credential: str | int
) -> None:
    if credential == "missing":
        headers = {}
    elif credential == "malformed":
        headers = {"Authorization": "Bearer not-a-token"}
    else:
        headers = auth(int(credential))

    response = client.get(url, headers=headers)

    assert_error(response, 401, "UNAUTHORIZED", "Could not validate credentials")
    assert store.calls == []


# --- Browsing ---------------------------------------------------------------------------


def test_browsing_returns_a_page_in_the_envelope(
    client: TestClient, store: FakeStore, session: FakeSession
) -> None:
    response = client.get(ARTICLES, headers=auth())

    assert response.status_code == 200
    body = response.json()
    assert list(body) == ["data"]
    page = body["data"]
    assert (page["total"], page["limit"], page["offset"]) == (2, 20, 0)
    assert [item["id"] for item in page["items"]] == [2, 1]
    assert [name for name, _ in store.calls] == ["count", "list"]
    assert store.calls[1][1]["user_id"] == 7
    assert store.calls[0][1]["conditions"] == []  # no filters: every article
    assert (session.commits, session.rollbacks, session.other_calls) == (
        0,
        0,
        [],
    )  # read-only


def test_browsing_passes_pagination_and_filters(
    client: TestClient, store: FakeStore
) -> None:
    response = client.get(
        ARTICLES,
        params={"limit": 1, "offset": 1, "category_id": 3, "source_id": 5},
        headers=auth(),
    )

    page = response.json()["data"]
    assert ([item["id"] for item in page["items"]], page["total"]) == ([1], 2)
    listing = store.calls[1][1]
    assert (listing["limit"], listing["offset"]) == (1, 1)
    sql, params = where_sql(listing["conditions"])
    assert "article_categories.category_id = %(category_id_1)s" in sql
    assert "article_sources.source_id = %(source_id_1)s" in sql
    assert (params["category_id_1"], params["source_id_1"]) == (3, 5)
    assert "user_sources" not in sql  # browsing is not limited to follows


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 101},
        {"offset": -1},
        {"category_id": 0},
        {"source_id": -3},
        {"category_id": "tech"},
        {"source_id": 2**63},
        {"limit": "many"},
    ],
)
def test_invalid_browse_parameters_are_rejected(
    client: TestClient, store: FakeStore, params: dict[str, Any]
) -> None:
    response = client.get(ARTICLES, params=params, headers=auth())

    assert_error(response, 422, "VALIDATION_ERROR")
    assert "many" not in response.text and "tech" not in response.text
    assert store.calls == []


# --- Article representation -------------------------------------------------------------


def test_an_article_shows_metadata_relations_and_the_users_state(
    client: TestClient, store: FakeStore
) -> None:
    listed_by = (
        Source(id=5, name="Second", feed_url="https://x/rss", etag="secret"),
        Source(id=4, name="First", feed_url="https://y/rss", is_active=False),
    )
    store.records = [
        make_record(
            11,
            sources=listed_by,
            categories=(TECH, AI),
            is_bookmarked=True,
            is_read=True,
            feedback=FeedbackType.LIKE,
        )
    ]

    response = client.get(f"{ARTICLES}/11", headers=auth())

    assert response.status_code == 200
    assert response.json() == {
        "data": {
            "id": 11,
            "title": "Article 11",
            "description": "Summary",
            "original_url": "https://news.example.com/11?utm=rss",
            "canonical_url": "https://news.example.com/11",
            "author": "Ada",
            "image_url": None,
            "published_at": "2026-11-20T12:00:00Z",  # converted to UTC
            "sources": [{"id": 5, "name": "Second"}, {"id": 4, "name": "First"}],
            "categories": [
                {"id": 1, "name": "Technology", "slug": "technology"},
                {"id": 3, "name": "AI", "slug": "artificial-intelligence"},
            ],
            "is_bookmarked": True,
            "is_read": True,
            "feedback": "LIKE",
        }
    }
    assert store.calls == [("get", {"user_id": 7, "article_id": 11})]
    assert "2001" not in response.text and "ingested_at" not in response.text
    assert "secret" not in response.text and "feed_url" not in response.text


def test_the_public_article_has_exactly_the_documented_fields() -> None:
    assert set(ArticlePublic.model_fields) == ARTICLE_FIELDS


def test_an_undated_article_has_a_null_date(
    client: TestClient, store: FakeStore
) -> None:
    item = client.get(f"{ARTICLES}/1", headers=auth()).json()["data"]

    assert item["published_at"] is None
    assert (item["sources"], item["categories"], item["feedback"]) == ([], [], None)


def test_a_missing_article_is_404(client: TestClient, store: FakeStore) -> None:
    response = client.get(f"{ARTICLES}/999", headers=auth())

    assert_error(
        response, 404, "ARTICLE_NOT_FOUND", "The requested article does not exist."
    )


@pytest.mark.parametrize("article_id", ["0", "-1", "abc", str(2**63)])
def test_invalid_article_ids_are_rejected(
    client: TestClient, store: FakeStore, article_id: str
) -> None:
    response = client.get(f"{ARTICLES}/{article_id}", headers=auth())

    assert_error(response, 422, "VALIDATION_ERROR")
    assert store.calls == []


# --- Feed -------------------------------------------------------------------------------


def test_the_feed_is_built_from_the_users_feed_conditions(
    client: TestClient, store: FakeStore, session: FakeSession
) -> None:
    response = client.get(FEED, params={"sort": "latest"}, headers=auth())

    assert response.status_code == 200
    assert [i["id"] for i in response.json()["data"]["items"]] == [2, 1]
    count_conditions = store.calls[0][1]["conditions"]
    assert store.calls[1][1]["conditions"] is count_conditions
    sql, params = where_sql(count_conditions)
    assert "EXISTS (SELECT * FROM article_sources, user_sources" in sql
    assert "user_sources.source_id = article_sources.source_id" in sql
    assert "NOT (EXISTS (SELECT * FROM feedback" in sql
    assert "reading_history" not in sql  # no read filter by default
    assert set(params.values()) == {7, "DISMISS"}
    assert (session.commits, session.rollbacks, session.other_calls) == (0, 0, [])


@pytest.mark.parametrize(
    ("value", "negated"), [("true", False), ("false", True), ("1", False)]
)
def test_the_feed_filters_by_read_state(
    client: TestClient, store: FakeStore, value: str, negated: bool
) -> None:
    client.get(FEED, params={"is_read": value, "sort": "latest"}, headers=auth())

    sql, params = where_sql(store.calls[0][1]["conditions"])
    read_clause = (
        "EXISTS (SELECT * FROM reading_history WHERE reading_history.article_id"
        " = articles.id AND reading_history.user_id = %(user_id_3)s::BIGINT"
        " AND reading_history.is_read = true)"
    )
    assert read_clause in sql
    assert (f"NOT ({read_clause})" in sql) is negated
    assert params["user_id_3"] == 7


def test_feed_filters_and_pagination_are_passed_through(
    client: TestClient, store: FakeStore
) -> None:
    client.get(
        FEED,
        params={
            "category_id": 2,
            "source_id": 8,
            "limit": 5,
            "offset": 10,
            "sort": "latest",
        },
        headers=auth(),
    )

    listing = store.calls[1][1]
    assert (listing["user_id"], listing["limit"], listing["offset"]) == (7, 5, 10)
    sql, params = where_sql(listing["conditions"])
    assert "article_categories.category_id" in sql
    assert "article_sources.source_id = %(source_id_1)s" in sql
    assert (params["category_id_1"], params["source_id_1"]) == (2, 8)


def test_latest_is_the_chronological_sort(client: TestClient, store: FakeStore) -> None:
    assert client.get(FEED, params={"sort": "latest"}, headers=auth()).is_success
    assert [name for name, _ in store.calls] == ["count", "list"]


@pytest.mark.parametrize("params", [{}, {"sort": "recommended"}])
def test_recommended_is_the_default_sort(
    client: TestClient,
    store: FakeStore,
    monkeypatch: pytest.MonkeyPatch,
    params: dict[str, str],
) -> None:
    # The ranking itself is covered in test_feed_recommended_api.py.
    calls: list[dict[str, Any]] = []

    def recommended(db: Any, **kwargs: Any) -> ResultPage[ArticleRecord]:
        calls.append(kwargs)
        return ResultPage(items=store.records, total=2)

    monkeypatch.setattr(article_service, "get_recommended_feed", recommended)

    response = client.get(FEED, params=params, headers=auth())

    assert response.status_code == 200
    assert [i["id"] for i in response.json()["data"]["items"]] == [2, 1]
    assert [call["user_id"] for call in calls] == [7]
    assert store.calls == []  # the chronological queries are not used


@pytest.mark.parametrize(
    "params",
    [{"sort": "popular"}, {"sort": "LATEST"}, {"is_read": "maybe"}, {"limit": 0}],
)
def test_invalid_feed_parameters_are_rejected(
    client: TestClient, store: FakeStore, params: dict[str, Any]
) -> None:
    response = client.get(FEED, params=params, headers=auth())

    assert_error(response, 422, "VALIDATION_ERROR")
    assert "popular" not in response.text and "maybe" not in response.text
    assert store.calls == []


# --- Services ---------------------------------------------------------------------------


def test_services_never_commit_or_roll_back(store: FakeStore) -> None:
    session = FakeSession()

    article_service.browse_articles(
        session, user_id=7, category_id=None, source_id=None, limit=20, offset=0
    )
    article_service.get_feed(
        session,
        user_id=7,
        category_id=None,
        source_id=None,
        is_read=None,
        limit=20,
        offset=0,
    )
    article_service.get_article(session, user_id=7, article_id=2)
    with pytest.raises(article_service.ArticleNotFoundError):
        article_service.get_article(session, user_id=7, article_id=404)

    assert (session.commits, session.rollbacks, session.other_calls) == (0, 0, [])


# --- Real statements (compiled, not executed) -------------------------------------------


def test_the_page_is_ordered_newest_first_undated_last_then_by_id() -> None:
    sql, params = compiled(
        article_read_repository.page_statement(
            user_id=7, conditions=[], limit=20, offset=40
        )
    )

    assert sql.endswith(
        "ORDER BY articles.published_at DESC NULLS LAST, articles.id DESC"
        " LIMIT %(param_1)s::INTEGER OFFSET %(param_2)s::INTEGER"
    )
    assert (params["param_1"], params["param_2"]) == (20, 40)


def test_the_users_state_is_computed_in_the_page_query_for_that_user() -> None:
    sql, params = compiled(
        article_read_repository.page_statement(
            user_id=7, conditions=[], limit=20, offset=0
        )
    )

    assert "FROM bookmarks WHERE bookmarks.article_id = articles.id" in sql
    assert ") AS is_bookmarked" in sql
    assert "reading_history.is_read = true) AS is_read" in sql
    assert ") AS feedback" in sql
    # Every user-scoped parameter is the caller's id; nothing else is bound.
    assert set(params.values()) == {7, 20, 0}
    assert [k for k, v in params.items() if v == 7] == [
        "user_id_1",
        "user_id_2",
        "user_id_3",
    ]


def test_browse_conditions_only_filter_what_was_asked() -> None:
    assert article_read_repository.browse_conditions() == []
    sql, _ = where_sql(article_read_repository.browse_conditions(category_id=1))
    assert "article_categories" in sql and "article_sources" not in sql
    sql, _ = where_sql(article_read_repository.browse_conditions(source_id=1))
    assert "article_sources" in sql and "article_categories" not in sql
    # Browsing ignores whether the source is active.
    assert "is_active" not in sql


def test_the_feed_keeps_inactive_followed_sources_and_only_excludes_dismissals() -> (
    None
):
    sql, params = where_sql(article_read_repository.feed_conditions(user_id=7))

    assert "is_active" not in sql
    assert "LIKE" not in params.values() and "DISLIKE" not in params.values()
    assert "feedback.feedback_type = %(feedback_type_1)s" in sql
    assert params["feedback_type_1"] == "DISMISS"
    assert sql.count("EXISTS") == 2  # follows; not dismissed


def test_the_count_query_has_no_ordering_or_paging() -> None:
    sql, _ = where_sql(article_read_repository.feed_conditions(user_id=7))

    assert sql.startswith("SELECT count(*) AS count_1 FROM articles WHERE")
    assert "ORDER BY" not in sql and "LIMIT" not in sql


def test_detail_uses_the_page_query_with_an_id_condition() -> None:
    captured: list[Any] = []

    class Capture:
        def execute(self, statement: Any) -> Any:
            captured.append(statement)
            return type("Result", (), {"all": staticmethod(list)})()

    assert article_read_repository.get_article(Capture(), user_id=7, article_id=11) is (
        None
    )
    sql, params = compiled(captured[0])
    assert "WHERE articles.id = %(id_1)s" in sql
    assert params["id_1"] == 11
    assert len(captured) == 1  # no relation queries for a missing article


def test_relations_are_loaded_in_two_ordered_batches() -> None:
    article = Article(id=11, title="t", canonical_url="c", original_url="o")
    captured: list[Any] = []

    class Capture:
        def execute(self, statement: Any) -> list:
            captured.append(statement)
            return []

    records = article_read_repository._with_relations(
        Capture(), [(article, True, False, "DISLIKE")]
    )

    assert len(captured) == 2
    sources_sql, sources_params = compiled(captured[0])
    categories_sql, _ = compiled(captured[1])
    assert "JOIN sources ON sources.id = article_sources.source_id" in sources_sql
    assert sources_sql.endswith(
        "ORDER BY article_sources.article_id, article_sources.id"
    )
    assert categories_sql.endswith(
        "ORDER BY article_categories.article_id, categories.id"
    )
    assert list(sources_params.values()) == [[11]]
    assert records == [
        ArticleRecord(
            article=article,
            sources=(),
            categories=(),
            is_bookmarked=True,
            is_read=False,
            feedback=FeedbackType.DISLIKE,
        )
    ]


# --- OpenAPI ----------------------------------------------------------------------------


def test_openapi_documents_the_endpoints(client: TestClient) -> None:
    paths = client.app.openapi()["paths"]
    listing = paths[ARTICLES]["get"]
    detail = paths[f"{ARTICLES}/{{article_id}}"]["get"]
    feed = paths[FEED]["get"]

    assert set(paths[ARTICLES]) == {"get"}
    assert set(paths[f"{ARTICLES}/{{article_id}}"]) == {"get"}
    assert set(paths[FEED]) == {"get"}
    assert set(listing["responses"]) == {"200", "401", "422"}
    assert set(detail["responses"]) == {"200", "401", "404", "422"}
    assert set(feed["responses"]) == {"200", "401", "422"}
    for operation in (listing, detail, feed):
        assert operation["security"] == [{"HTTPBearer": []}]
    assert {p["name"] for p in listing["parameters"]} == {
        "limit",
        "offset",
        "category_id",
        "source_id",
    }
    feed_parameters = {p["name"]: p for p in feed["parameters"]}
    assert set(feed_parameters) == {
        "limit",
        "offset",
        "category_id",
        "source_id",
        "is_read",
        "sort",
    }
    sort_schema = feed_parameters["sort"]["schema"]
    assert sort_schema.get("default") == "recommended"


def test_articles_and_the_feed_are_read_only_apart_from_user_interactions(
    client: TestClient,
) -> None:
    paths = client.app.openapi()["paths"]
    article = f"{ARTICLES}/{{article_id}}"

    content = {
        p: set(ops) for p, ops in paths.items() if p.startswith((ARTICLES, FEED))
    }
    assert content == {
        ARTICLES: {"get"},
        article: {"get"},
        FEED: {"get"},
        # M3-B: the user's own interactions with an article.
        f"{article}/bookmark": {"post", "delete"},
        f"{article}/open": {"post"},
        f"{article}/read": {"put", "delete"},
        f"{article}/feedback": {"put", "delete"},
    }
