"""Unit tests for the read-only source catalog (no database needed).

``get_db`` is overridden with a fake session that only answers the authentication
lookup; the source repository functions are replaced with in-memory fakes that
record their arguments. Real SQL (filtering, ordering, paging, ``is_followed``) is
tested against PostgreSQL in test_postgres_sources_catalog.py.
"""

import ast
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import SECRET, FakeSession, api_client, app_settings, auth
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.v1 import sources as sources_module
from app.core.dependencies import get_current_user
from app.core.security import create_access_token
from app.models import Category, Source, User
from app.repositories import source as source_repository
from app.schemas.pagination import Page, PaginationParams
from app.schemas.source import SourcePublic
from app.services import source as source_service

pytestmark = pytest.mark.usefixtures("isolated_env")

LIST_URL = "/api/v1/sources"
UNAUTHORIZED = {
    "error": {"code": "UNAUTHORIZED", "message": "Could not validate credentials"}
}
NOT_FOUND = {
    "error": {
        "code": "SOURCE_NOT_FOUND",
        "message": "The requested source does not exist.",
    }
}
PUBLIC_FIELDS = {
    "id",
    "name",
    "feed_url",
    "website_url",
    "description",
    "category",
    "is_followed",
}


TECH = Category(id=1, name="Technology", slug="technology")


def make_source(source_id: int, name: str) -> Source:
    return Source(
        id=source_id,
        name=name,
        feed_url=f"https://example.com/{source_id}/rss",
        website_url=f"https://example.com/{source_id}",
        description=f"About {name}",
        category_id=TECH.id,
        category=TECH,
        is_active=True,
        etag='W/"secret-etag"',
        last_modified="Wed, 21 Oct 2015 07:28:00 GMT",
    )


class FakeCatalog:
    """Stands in for the source repository; records how it was called."""

    def __init__(self) -> None:
        self.rows: list[tuple[Source, bool]] = [
            (make_source(1, "Ars Technica"), True),
            (make_source(2, "Hacker News"), False),
        ]
        self.total = 2
        self.list_calls: list[dict[str, Any]] = []
        self.get_calls: list[dict[str, Any]] = []

    def list_active(self, db: Any, *, user_id: int, limit: int, offset: int):
        self.list_calls.append({"user_id": user_id, "limit": limit, "offset": offset})
        return self.rows

    def count_active(self, db: Any) -> int:
        return self.total

    def get_active(self, db: Any, *, source_id: int, user_id: int):
        self.get_calls.append({"source_id": source_id, "user_id": user_id})
        return next(((s, f) for s, f in self.rows if s.id == source_id), None)


@pytest.fixture
def catalog(monkeypatch: pytest.MonkeyPatch) -> FakeCatalog:
    fake = FakeCatalog()
    monkeypatch.setattr(source_repository, "list_active", fake.list_active)
    monkeypatch.setattr(source_repository, "count_active", fake.count_active)
    monkeypatch.setattr(source_repository, "get_active", fake.get_active)
    return fake


@pytest.fixture
def session() -> FakeSession:
    return FakeSession(
        User(
            id=7, name="Ada", email="ada@example.com", password_hash="x", is_active=True
        ),
        User(
            id=8, name="Gone", email="g@example.com", password_hash="x", is_active=False
        ),
    )


@pytest.fixture
def client(session: FakeSession, catalog: FakeCatalog) -> TestClient:
    return api_client(session, app_settings(SECRET))


def assert_validation_error(response: Any) -> None:
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


# --- Listing -----------------------------------------------------------------------------


def test_list_returns_a_page_inside_the_data_envelope(client: TestClient) -> None:
    response = client.get(LIST_URL, headers=auth())

    assert response.status_code == 200
    body = response.json()
    assert list(body) == ["data"]
    assert set(body["data"]) == {"items", "total", "limit", "offset"}
    assert body["data"]["total"] == 2
    assert [item["name"] for item in body["data"]["items"]] == [
        "Ars Technica",
        "Hacker News",
    ]


def test_list_items_expose_only_public_fields(client: TestClient) -> None:
    item = client.get(LIST_URL, headers=auth()).json()["data"]["items"][0]

    assert set(item) == PUBLIC_FIELDS
    assert item == {
        "id": 1,
        "name": "Ars Technica",
        "feed_url": "https://example.com/1/rss",
        "website_url": "https://example.com/1",
        "description": "About Ars Technica",
        "category": {"id": 1, "name": "Technology", "slug": "technology"},
        "is_followed": True,
    }


def test_internal_ingestion_fields_are_never_exposed(client: TestClient) -> None:
    text = client.get(LIST_URL, headers=auth()).text

    for forbidden in (
        "etag",
        "secret-etag",
        "last_modified",
        "2015",
        "last_attempted_at",
        "last_successful_at",
        "is_active",
    ):
        assert forbidden not in text


def test_is_followed_comes_from_the_repository_per_item(client: TestClient) -> None:
    items = client.get(LIST_URL, headers=auth()).json()["data"]["items"]

    assert [item["is_followed"] for item in items] == [True, False]


def test_default_pagination_values(client: TestClient, catalog: FakeCatalog) -> None:
    data = client.get(LIST_URL, headers=auth()).json()["data"]

    assert (data["limit"], data["offset"]) == (20, 0)
    assert catalog.list_calls == [{"user_id": 7, "limit": 20, "offset": 0}]


@pytest.mark.parametrize(
    ("query", "limit", "offset"),
    [
        ({"limit": 1}, 1, 0),
        ({"limit": 100}, 100, 0),
        ({"offset": 40}, 20, 40),
        ({"limit": 5, "offset": 10}, 5, 10),
        ({"limit": "7", "offset": "3"}, 7, 3),
    ],
)
def test_custom_pagination_is_passed_through(
    client: TestClient,
    catalog: FakeCatalog,
    query: dict[str, Any],
    limit: int,
    offset: int,
) -> None:
    data = client.get(LIST_URL, params=query, headers=auth()).json()["data"]

    assert (data["limit"], data["offset"]) == (limit, offset)
    assert catalog.list_calls[-1] == {"user_id": 7, "limit": limit, "offset": offset}


@pytest.mark.parametrize(
    "query",
    [
        {"limit": 0},
        {"limit": -1},
        {"limit": 101},
        {"limit": 1000},
        {"limit": "abc"},
        {"limit": "1.5"},
        {"offset": -1},
        {"offset": "abc"},
    ],
)
def test_invalid_pagination_is_rejected(
    client: TestClient, catalog: FakeCatalog, query: dict[str, Any]
) -> None:
    response = client.get(LIST_URL, params=query, headers=auth())

    assert_validation_error(response)
    assert catalog.list_calls == []


def test_empty_catalog(client: TestClient, catalog: FakeCatalog) -> None:
    catalog.rows, catalog.total = [], 0

    data = client.get(LIST_URL, headers=auth()).json()["data"]

    assert data == {"items": [], "total": 0, "limit": 20, "offset": 0}


def test_total_is_independent_of_the_page(
    client: TestClient, catalog: FakeCatalog
) -> None:
    catalog.total = 57

    data = client.get(LIST_URL, params={"limit": 2}, headers=auth()).json()["data"]

    assert data["total"] == 57
    assert len(data["items"]) == 2


def test_user_id_comes_only_from_the_token(
    client: TestClient, catalog: FakeCatalog
) -> None:
    client.get(LIST_URL, params={"user_id": 8}, headers=auth(7))

    assert catalog.list_calls[-1]["user_id"] == 7


# --- Detail --------------------------------------------------------------------------------


def test_detail_returns_one_source(client: TestClient, catalog: FakeCatalog) -> None:
    response = client.get(f"{LIST_URL}/2", headers=auth())

    assert response.status_code == 200
    body = response.json()
    assert list(body) == ["data"]
    assert set(body["data"]) == PUBLIC_FIELDS
    assert body["data"]["id"] == 2
    assert body["data"]["is_followed"] is False
    assert catalog.get_calls == [{"source_id": 2, "user_id": 7}]


def test_missing_or_inactive_source_returns_404(client: TestClient) -> None:
    """The repository returns None for both; the API cannot tell them apart."""
    response = client.get(f"{LIST_URL}/999", headers=auth())

    assert response.status_code == 404
    assert response.json() == NOT_FOUND


@pytest.mark.parametrize("source_id", ["0", "-1", "abc", "1.5", str(2**63)])
def test_invalid_source_id_is_rejected(
    client: TestClient, catalog: FakeCatalog, source_id: str
) -> None:
    assert_validation_error(client.get(f"{LIST_URL}/{source_id}", headers=auth()))
    assert catalog.get_calls == []


def test_largest_bigint_id_is_accepted(
    client: TestClient, catalog: FakeCatalog
) -> None:
    response = client.get(f"{LIST_URL}/{2**63 - 1}", headers=auth())

    assert response.status_code == 404  # valid id, simply not in the catalog
    assert catalog.get_calls[-1]["source_id"] == 2**63 - 1


# --- Authentication -------------------------------------------------------------------------


@pytest.mark.parametrize("url", [LIST_URL, f"{LIST_URL}/1"])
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
    client: TestClient, catalog: FakeCatalog, url: str, headers: dict[str, str]
) -> None:
    response = client.get(url, headers=headers)

    assert response.status_code == 401
    assert response.json() == UNAUTHORIZED
    assert response.headers["www-authenticate"] == "Bearer"
    assert catalog.list_calls == catalog.get_calls == []


@pytest.mark.parametrize("url", [LIST_URL, f"{LIST_URL}/1"])
def test_expired_token_and_inactive_user_are_rejected(
    client: TestClient, url: str
) -> None:
    expired = create_access_token(7, expires_delta=timedelta(seconds=-5))

    assert (
        client.get(url, headers={"Authorization": f"Bearer {expired}"}).status_code
        == 401
    )
    assert client.get(url, headers=auth(8)).status_code == 401


def test_authentication_happens_before_pagination_validation(
    client: TestClient,
) -> None:
    response = client.get(LIST_URL, params={"limit": 0})

    assert response.status_code == 401


# --- Read-only behaviour and architecture -----------------------------------------------------


@pytest.mark.parametrize("url", [LIST_URL, f"{LIST_URL}/1", f"{LIST_URL}/999"])
def test_catalog_requests_write_nothing(
    client: TestClient, session: FakeSession, url: str
) -> None:
    client.get(url, headers=auth())

    assert (session.commits, session.rollbacks, session.other_calls) == (0, 0, [])


def test_routes_use_the_existing_get_current_user_dependency() -> None:
    for route in sources_module.router.routes:
        calls = [dependency.call for dependency in route.dependant.dependencies]
        assert get_current_user in calls, route.path


def test_route_handlers_delegate_to_the_service_only() -> None:
    tree = ast.parse(Path(sources_module.__file__).read_text(encoding="utf-8"))
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    called = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }

    assert "source_repository" not in names
    assert not called & {"commit", "rollback", "flush", "add", "execute", "scalar"}


def test_service_list_combines_page_and_total(catalog: FakeCatalog) -> None:
    result = source_service.list_catalog(None, user_id=7, limit=1, offset=0)  # type: ignore[arg-type]

    assert result.total == 2
    assert len(result.items) == 2  # whatever the repository returned
    assert catalog.list_calls == [{"user_id": 7, "limit": 1, "offset": 0}]


def test_service_detail_raises_for_missing_source(catalog: FakeCatalog) -> None:
    with pytest.raises(source_service.SourceNotFoundError):
        source_service.get_catalog_source(None, source_id=404, user_id=7)  # type: ignore[arg-type]


# --- Schemas ------------------------------------------------------------------------------------


def test_pagination_params_defaults_and_bounds() -> None:
    assert PaginationParams().model_dump() == {"limit": 20, "offset": 0}
    assert PaginationParams(limit=100, offset=5).limit == 100
    for bad in ({"limit": 0}, {"limit": 101}, {"offset": -1}):
        with pytest.raises(ValidationError):
            PaginationParams(**bad)


def test_page_is_generic() -> None:
    page = Page[int](items=[1, 2], total=10, limit=2, offset=4)

    assert page.model_dump() == {"items": [1, 2], "total": 10, "limit": 2, "offset": 4}


def test_source_public_has_only_public_fields() -> None:
    assert set(SourcePublic.model_fields) == PUBLIC_FIELDS
    dumped = SourcePublic.from_source(
        make_source(3, "X"), is_followed=False
    ).model_dump()
    assert "etag" not in dumped and "last_modified" not in dumped


# --- OpenAPI ---------------------------------------------------------------------------------------


def test_openapi_documents_the_catalog(client: TestClient) -> None:
    openapi = client.app.openapi()
    listing = openapi["paths"][LIST_URL]["get"]
    detail = openapi["paths"][f"{LIST_URL}/{{source_id}}"]["get"]
    error_ref = {"$ref": "#/components/schemas/ErrorResponse"}

    assert set(listing["responses"]) == {"200", "401", "422"}
    assert set(detail["responses"]) == {"200", "401", "404", "422"}
    for operation, codes in (
        (listing, ("401", "422")),
        (detail, ("401", "404", "422")),
    ):
        assert operation["security"] == [{"HTTPBearer": []}]
        for code in codes:
            schema = operation["responses"][code]["content"]["application/json"]
            assert schema["schema"] == error_ref
    params = {p["name"]: p for p in listing["parameters"]}
    assert set(params) == {"limit", "offset"}
    assert params["limit"]["schema"]["minimum"] == 1
    assert params["limit"]["schema"]["maximum"] == 100
    assert params["limit"]["schema"]["default"] == 20
    assert params["offset"]["schema"]["minimum"] == 0
    assert set(openapi["components"]["schemas"]["SourcePublic"]["properties"]) == (
        PUBLIC_FIELDS
    )


def test_catalog_endpoints_remain_read_only(client: TestClient) -> None:
    """Following lives under /users/me/sources (Stage 2C), never under /sources."""
    paths = client.app.openapi()["paths"]

    assert set(paths[LIST_URL]) == {"get"}
    assert set(paths[f"{LIST_URL}/{{source_id}}"]) == {"get"}
