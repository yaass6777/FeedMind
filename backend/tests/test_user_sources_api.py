"""Unit tests for ``/api/v1/users/me/sources`` (no database needed).

``get_db`` is overridden with a fake session that answers the authentication
lookup and counts commits/rollbacks. The source and subscription repository
functions are replaced by in-memory fakes, so the real services run. Real SQL is
covered in test_postgres_user_sources.py.
"""

import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import SECRET, FakeSession, api_client, app_settings, assert_error, auth
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError, OperationalError

from app.api.v1 import user_sources as routes_module
from app.core.dependencies import get_current_user
from app.core.security import create_access_token
from app.db.errors import is_unique_violation
from app.models import Category, Source, User
from app.repositories import source as source_repository
from app.repositories import user_source as user_source_repository
from app.schemas.source import FollowedSource
from app.services import subscription as subscription_service
from app.services.source import SourceNotFoundError

pytestmark = pytest.mark.usefixtures("isolated_env")

URL = "/api/v1/users/me/sources"
IST = timezone(timedelta(hours=5, minutes=30))
FOLLOWED_AT = datetime(2026, 3, 1, 12, 30, tzinfo=IST)
TECH = Category(id=1, name="Technology", slug="technology")
FOLLOWED_FIELDS = {
    "id",
    "name",
    "feed_url",
    "website_url",
    "description",
    "category",
    "is_active",
    "followed_at",
}
LEAK_MARKERS = (
    "uq_user_sources",
    "duplicate key",
    "INSERT INTO",
    "IntegrityError",
    "psycopg",
    "Traceback",
)


def make_source(source_id: int, *, is_active: bool = True) -> Source:
    return Source(
        id=source_id,
        name=f"Source {source_id}",
        feed_url=f"https://example.com/{source_id}/rss",
        website_url=f"https://example.com/{source_id}",
        description=None,
        category_id=TECH.id,
        category=TECH,
        is_active=is_active,
        etag='W/"secret-etag"',
        last_modified="Wed, 21 Oct 2015 07:28:00 GMT",
    )


class DbError(Exception):
    def __init__(self, sqlstate: str, constraint: str | None) -> None:
        super().__init__(f"duplicate key value violates unique constraint {constraint}")
        self.sqlstate = sqlstate
        self.diag = SimpleNamespace(constraint_name=constraint)


def integrity_error(
    sqlstate: str = "23505", constraint: str = "uq_user_sources_user_id_source_id"
) -> IntegrityError:
    return IntegrityError(
        "INSERT INTO user_sources ...", {}, DbError(sqlstate, constraint)
    )


class FakeStore:
    """In-memory sources and subscriptions behind the repository functions."""

    def __init__(self) -> None:
        self.sources = {
            1: make_source(1),
            2: make_source(2),
            3: make_source(3, is_active=False),
        }
        self.follows: dict[tuple[int, int], datetime] = {(7, 2): FOLLOWED_AT}
        self.add_error: Exception | None = None
        self.calls: list[tuple[str, dict[str, Any]]] = []

    # source_repository.get_active
    def get_active(self, db: Any, *, source_id: int, user_id: int):
        self.calls.append(("get_active", {"source_id": source_id, "user_id": user_id}))
        source = self.sources.get(source_id)
        if source is None or not source.is_active:
            return None
        return source, (user_id, source_id) in self.follows

    # user_source_repository.*
    def add(self, db: Any, *, user_id: int, source_id: int):
        self.calls.append(("add", {"user_id": user_id, "source_id": source_id}))
        if self.add_error is not None:
            raise self.add_error
        self.follows[(user_id, source_id)] = FOLLOWED_AT
        return SimpleNamespace(followed_at=FOLLOWED_AT)

    def delete_for_user(self, db: Any, *, user_id: int, source_id: int) -> bool:
        self.calls.append(("delete", {"user_id": user_id, "source_id": source_id}))
        return self.follows.pop((user_id, source_id), None) is not None

    def list_for_user(self, db: Any, *, user_id: int, limit: int, offset: int):
        self.calls.append(
            ("list", {"user_id": user_id, "limit": limit, "offset": offset})
        )
        mine = sorted(
            (
                (self.sources[s], at)
                for (u, s), at in self.follows.items()
                if u == user_id
            ),
            key=lambda pair: pair[1],
            reverse=True,
        )
        return mine[offset : offset + limit]

    def count_for_user(self, db: Any, *, user_id: int) -> int:
        self.calls.append(("count", {"user_id": user_id}))
        return sum(1 for (u, _) in self.follows if u == user_id)


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> FakeStore:
    fake = FakeStore()
    monkeypatch.setattr(source_repository, "get_active", fake.get_active)
    for name in ("add", "delete_for_user", "list_for_user", "count_for_user"):
        monkeypatch.setattr(user_source_repository, name, getattr(fake, name))
    return fake


@pytest.fixture
def session() -> FakeSession:
    return FakeSession(
        User(
            id=7, name="Ada", email="ada@example.com", password_hash="x", is_active=True
        ),
        User(
            id=8, name="Bob", email="bob@example.com", password_hash="x", is_active=True
        ),
        User(
            id=9, name="Gone", email="g@example.com", password_hash="x", is_active=False
        ),
    )


@pytest.fixture
def client(session: FakeSession, store: FakeStore) -> TestClient:
    return api_client(session, app_settings(SECRET))


# --- Authentication ------------------------------------------------------------------------

ENDPOINTS = [("get", URL), ("post", f"{URL}/1"), ("delete", f"{URL}/2")]


@pytest.mark.parametrize(("method", "url"), ENDPOINTS)
@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer garbage.token.value"},
        {"Authorization": "Basic dXNlcjpwYXNz"},
    ],
    ids=["missing", "invalid", "not-bearer"],
)
def test_authentication_is_required(
    client: TestClient,
    session: FakeSession,
    store: FakeStore,
    method: str,
    url: str,
    headers: dict[str, str],
) -> None:
    response = getattr(client, method)(url, headers=headers)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHORIZED"
    assert response.headers["www-authenticate"] == "Bearer"
    assert store.calls == []
    assert (session.commits, session.rollbacks) == (0, 0)


@pytest.mark.parametrize(("method", "url"), ENDPOINTS)
def test_expired_token_and_inactive_user_are_rejected(
    client: TestClient, method: str, url: str
) -> None:
    expired = create_access_token(7, expires_delta=timedelta(seconds=-5))

    assert (
        getattr(client, method)(
            url, headers={"Authorization": f"Bearer {expired}"}
        ).status_code
        == 401
    )
    assert getattr(client, method)(url, headers=auth(9)).status_code == 401


@pytest.mark.parametrize(("method", "url"), ENDPOINTS)
def test_user_id_comes_only_from_the_token(
    client: TestClient, store: FakeStore, method: str, url: str
) -> None:
    getattr(client, method)(f"{url}?user_id=8", headers=auth(7))

    assert store.calls
    assert all(call["user_id"] == 7 for _, call in store.calls)


# --- Listing ----------------------------------------------------------------------------------


def test_list_returns_followed_sources_in_a_page(
    client: TestClient, session: FakeSession
) -> None:
    response = client.get(URL, headers=auth())

    assert response.status_code == 200
    body = response.json()
    assert list(body) == ["data"]
    assert set(body["data"]) == {"items", "total", "limit", "offset"}
    assert body["data"]["total"] == 1
    (item,) = body["data"]["items"]
    assert set(item) == FOLLOWED_FIELDS
    assert item["id"] == 2
    assert item["is_active"] is True
    assert item["category"] == {"id": 1, "name": "Technology", "slug": "technology"}
    assert (session.commits, session.rollbacks) == (0, 0)


def test_followed_at_is_iso_8601_utc(client: TestClient) -> None:
    value = client.get(URL, headers=auth()).json()["data"]["items"][0]["followed_at"]

    parsed = datetime.fromisoformat(value)
    assert parsed.utcoffset() == timedelta(0)
    assert parsed == FOLLOWED_AT


def test_list_includes_inactive_followed_sources(
    client: TestClient, store: FakeStore
) -> None:
    store.follows[(7, 3)] = FOLLOWED_AT + timedelta(days=1)

    items = client.get(URL, headers=auth()).json()["data"]["items"]

    assert [(item["id"], item["is_active"]) for item in items] == [
        (3, False),
        (2, True),
    ]


def test_list_never_exposes_ingestion_fields(client: TestClient) -> None:
    text = client.get(URL, headers=auth()).text

    for forbidden in ("etag", "secret-etag", "last_modified", "2015", "is_followed"):
        assert forbidden not in text


def test_list_is_empty_for_a_user_without_follows(client: TestClient) -> None:
    data = client.get(URL, headers=auth(8)).json()["data"]

    assert data == {"items": [], "total": 0, "limit": 20, "offset": 0}


def test_default_and_custom_pagination(client: TestClient, store: FakeStore) -> None:
    client.get(URL, headers=auth())
    client.get(URL, params={"limit": 5, "offset": 10}, headers=auth())

    lists = [call for name, call in store.calls if name == "list"]
    assert lists == [
        {"user_id": 7, "limit": 20, "offset": 0},
        {"user_id": 7, "limit": 5, "offset": 10},
    ]


@pytest.mark.parametrize(
    "params",
    [{"limit": 0}, {"limit": 101}, {"limit": "x"}, {"offset": -1}, {"offset": "x"}],
)
def test_invalid_pagination_is_rejected(
    client: TestClient, store: FakeStore, params: dict[str, Any]
) -> None:
    assert_error(
        client.get(URL, params=params, headers=auth()), 422, "VALIDATION_ERROR"
    )
    assert store.calls == []


def test_total_is_independent_of_the_page(client: TestClient, store: FakeStore) -> None:
    store.follows[(7, 1)] = FOLLOWED_AT - timedelta(days=1)

    data = client.get(URL, params={"limit": 1}, headers=auth()).json()["data"]

    assert data["total"] == 2
    assert len(data["items"]) == 1


# --- Follow ---------------------------------------------------------------------------------


def test_follow_returns_201_with_the_followed_source(
    client: TestClient, session: FakeSession, store: FakeStore
) -> None:
    response = client.post(f"{URL}/1", headers=auth())

    assert response.status_code == 201
    body = response.json()
    assert list(body) == ["data"]
    assert set(body["data"]) == FOLLOWED_FIELDS
    assert body["data"]["id"] == 1
    assert datetime.fromisoformat(body["data"]["followed_at"]) == FOLLOWED_AT
    assert (7, 1) in store.follows
    assert (session.commits, session.rollbacks) == (1, 0)


def test_already_following_returns_409(
    client: TestClient, session: FakeSession, store: FakeStore
) -> None:
    response = client.post(f"{URL}/2", headers=auth())

    assert_error(response, 409, "ALREADY_FOLLOWING", "You already follow this source.")
    assert not any(name == "add" for name, _ in store.calls)
    assert (session.commits, session.rollbacks) == (0, 1)


@pytest.mark.parametrize("source_id", [3, 999])
def test_missing_or_inactive_source_returns_404(
    client: TestClient, session: FakeSession, store: FakeStore, source_id: int
) -> None:
    response = client.post(f"{URL}/{source_id}", headers=auth())

    assert_error(
        response, 404, "SOURCE_NOT_FOUND", "The requested source does not exist."
    )
    assert (7, source_id) not in store.follows
    assert (session.commits, session.rollbacks) == (0, 1)


def test_lost_race_on_unique_constraint_returns_409_after_rollback(
    client: TestClient, session: FakeSession, store: FakeStore
) -> None:
    """Up-front check says "not following", then the constraint fires."""
    store.add_error = integrity_error()

    response = client.post(f"{URL}/1", headers=auth())

    assert_error(response, 409, "ALREADY_FOLLOWING")
    assert (session.commits, session.rollbacks) == (0, 1)
    for marker in LEAK_MARKERS:
        assert marker not in response.text


@pytest.mark.parametrize(
    ("sqlstate", "constraint"),
    [
        ("23505", "uq_users_email"),  # unique violation, but another constraint
        ("23503", "fk_user_sources_source_id_sources"),  # foreign key
        ("23514", "ck_something"),  # check
    ],
)
def test_other_integrity_errors_are_a_generic_500_after_rollback(
    client: TestClient,
    session: FakeSession,
    store: FakeStore,
    sqlstate: str,
    constraint: str,
) -> None:
    store.add_error = integrity_error(sqlstate, constraint)

    response = client.post(f"{URL}/1", headers=auth())

    assert_error(
        response, 500, "INTERNAL_SERVER_ERROR", "An unexpected error occurred."
    )
    assert (session.commits, session.rollbacks) == (0, 1)
    for marker in LEAK_MARKERS:
        assert marker not in response.text


def test_unexpected_failure_while_following_rolls_back(
    client: TestClient, session: FakeSession, store: FakeStore
) -> None:
    store.add_error = OperationalError("INSERT ...", {}, Exception("db:5432 down"))

    response = client.post(f"{URL}/1", headers=auth())

    assert_error(response, 500, "INTERNAL_SERVER_ERROR")
    assert (session.commits, session.rollbacks) == (0, 1)
    assert "db:5432" not in response.text


# --- Unfollow -----------------------------------------------------------------------------------


def test_unfollow_returns_204_without_body(
    client: TestClient, session: FakeSession, store: FakeStore
) -> None:
    response = client.delete(f"{URL}/2", headers=auth())

    assert response.status_code == 204
    assert response.content == b""
    assert (7, 2) not in store.follows
    assert 2 in store.sources  # the source itself is untouched
    assert (session.commits, session.rollbacks) == (1, 0)


def test_unfollow_when_not_following_returns_404(
    client: TestClient, session: FakeSession
) -> None:
    response = client.delete(f"{URL}/1", headers=auth())

    assert_error(response, 404, "NOT_FOLLOWING", "You do not follow this source.")
    assert (session.commits, session.rollbacks) == (0, 1)


def test_cannot_unfollow_another_users_subscription(
    client: TestClient, store: FakeStore
) -> None:
    response = client.delete(f"{URL}/2", headers=auth(8))  # (7, 2) belongs to user 7

    assert_error(response, 404, "NOT_FOLLOWING")
    assert (7, 2) in store.follows


@pytest.mark.parametrize("method", ["post", "delete"])
@pytest.mark.parametrize("source_id", ["0", "-1", "abc", str(2**63)])
def test_invalid_source_id_is_rejected(
    client: TestClient, store: FakeStore, method: str, source_id: str
) -> None:
    response = getattr(client, method)(f"{URL}/{source_id}", headers=auth())

    assert_error(response, 422, "VALIDATION_ERROR")
    assert store.calls == []


# --- Services and transaction ownership ------------------------------------------------------


def test_list_service_is_read_only(session: FakeSession, store: FakeStore) -> None:
    result = subscription_service.list_followed(session, user_id=7, limit=20, offset=0)

    assert result.total == 1
    assert (session.commits, session.rollbacks) == (0, 0)


def test_follow_service_commits_once(session: FakeSession, store: FakeStore) -> None:
    result = subscription_service.follow_source(session, user_id=7, source_id=1)

    assert result.source.id == 1
    assert result.followed_at == FOLLOWED_AT
    assert (session.commits, session.rollbacks) == (1, 0)


def test_follow_service_translates_a_lost_race_without_chaining(
    session: FakeSession, store: FakeStore
) -> None:
    store.add_error = integrity_error()

    with pytest.raises(subscription_service.AlreadyFollowingError) as excinfo:
        subscription_service.follow_source(session, user_id=7, source_id=1)

    assert (session.commits, session.rollbacks) == (0, 1)
    assert excinfo.value.__cause__ is None
    assert excinfo.value.__suppress_context__ is True


def test_follow_service_reraises_other_integrity_errors(
    session: FakeSession, store: FakeStore
) -> None:
    error = integrity_error("23503", "fk_user_sources_source_id_sources")
    store.add_error = error

    with pytest.raises(IntegrityError) as excinfo:
        subscription_service.follow_source(session, user_id=7, source_id=1)

    assert excinfo.value is error
    assert session.rollbacks == 1


def test_follow_service_rolls_back_for_missing_source(
    session: FakeSession, store: FakeStore
) -> None:
    with pytest.raises(SourceNotFoundError):
        subscription_service.follow_source(session, user_id=7, source_id=999)

    assert (session.commits, session.rollbacks) == (0, 1)


def test_unfollow_service_commits_or_rolls_back(
    session: FakeSession, store: FakeStore
) -> None:
    subscription_service.unfollow_source(session, user_id=7, source_id=2)
    assert (session.commits, session.rollbacks) == (1, 0)

    with pytest.raises(subscription_service.NotFollowingError):
        subscription_service.unfollow_source(session, user_id=7, source_id=2)
    assert (session.commits, session.rollbacks) == (1, 1)


def test_unique_violation_helper_matches_only_the_named_constraint() -> None:
    assert is_unique_violation(integrity_error(), "uq_user_sources_user_id_source_id")
    assert not is_unique_violation(integrity_error(), "uq_users_email")
    assert not is_unique_violation(
        integrity_error("23503", "uq_user_sources_user_id_source_id"),
        "uq_user_sources_user_id_source_id",
    )
    plain = IntegrityError("x", {}, Exception("no sqlstate"))
    assert not is_unique_violation(plain, "uq_user_sources_user_id_source_id")


# --- Routes -------------------------------------------------------------------------------------


def test_routes_use_get_current_user() -> None:
    for route in routes_module.router.routes:
        calls = [dependency.call for dependency in route.dependant.dependencies]
        assert get_current_user in calls, route.path


def test_routes_delegate_to_the_service_only() -> None:
    tree = ast.parse(Path(routes_module.__file__).read_text(encoding="utf-8"))
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    # Method calls other than the route decorators (router.get/post/delete).
    called = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and not (
            isinstance(node.func.value, ast.Name) and node.func.value.id == "router"
        )
    }

    assert not names & {"source_repository", "user_source_repository"}
    assert not called & {
        "commit",
        "rollback",
        "flush",
        "add",
        "delete",
        "execute",
        "scalar",
        "add_all",
    }


def test_routes_pass_the_authenticated_user_to_the_service(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[dict[str, Any]] = []

    def fake_unfollow(db: Any, **kwargs: Any) -> None:
        seen.append(kwargs)

    monkeypatch.setattr(subscription_service, "unfollow_source", fake_unfollow)

    assert client.delete(f"{URL}/5", headers=auth(8)).status_code == 204
    assert seen == [{"user_id": 8, "source_id": 5}]


def test_followed_source_schema_fields() -> None:
    assert set(FollowedSource.model_fields) == FOLLOWED_FIELDS


def test_openapi_documents_the_endpoints(client: TestClient) -> None:
    paths = client.app.openapi()["paths"]
    listing = paths[URL]["get"]
    follow = paths[f"{URL}/{{source_id}}"]["post"]
    unfollow = paths[f"{URL}/{{source_id}}"]["delete"]

    assert set(paths[URL]) == {"get"}
    assert set(paths[f"{URL}/{{source_id}}"]) == {"post", "delete"}
    assert set(listing["responses"]) == {"200", "401", "422"}
    assert set(follow["responses"]) == {"201", "401", "404", "409", "422"}
    assert set(unfollow["responses"]) == {"204", "401", "404", "422"}
    assert "content" not in unfollow["responses"]["204"]
    for operation in (listing, follow, unfollow):
        assert operation["security"] == [{"HTTPBearer": []}]
    assert {p["name"] for p in listing["parameters"]} == {"limit", "offset"}


def test_catalog_endpoints_are_unchanged(client: TestClient) -> None:
    paths = client.app.openapi()["paths"]

    assert set(paths["/api/v1/sources"]) == {"get"}
    assert set(paths["/api/v1/sources/{source_id}"]) == {"get"}
