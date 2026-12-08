"""Authorization guarantees across the whole v1 API (no database needed).

Walks every route of every v1 router (cross-checked against OpenAPI so a new
router cannot be missed) and checks the master spec's authorization rules
(section 9.11): only registration, login and health are public; everything else
depends on ``get_current_user``; no route takes a user id from the request; and
protected request bodies reject unknown fields such as ``user_id``.
"""

import re
from collections.abc import Iterator
from typing import Any

import pytest
from conftest import SECRET, api_client, app_settings
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.api.v1 import (
    articles,
    auth,
    bookmarks,
    categories,
    feed,
    feedback,
    health,
    preferences,
    reading,
    sources,
    user_sources,
    users,
)
from app.core.dependencies import get_current_user

pytestmark = pytest.mark.usefixtures("isolated_env")

PREFIX = "/api/v1"
ROUTERS = [
    health,
    auth,
    users,
    user_sources,
    preferences,
    sources,
    categories,
    articles,
    feed,
    bookmarks,
    reading,
    feedback,
]
PUBLIC = {
    ("GET", "/health"),
    ("POST", "/auth/register"),
    ("POST", "/auth/login"),
}


def all_routes() -> list[tuple[str, APIRoute]]:
    return [
        (method, route)
        for module in ROUTERS
        for route in module.router.routes
        if isinstance(route, APIRoute)
        for method in sorted(route.methods)
    ]


ROUTES = all_routes()
PROTECTED = [(m, r) for m, r in ROUTES if (m, r.path) not in PUBLIC]


def route_id(item: tuple[str, APIRoute]) -> str:
    return f"{item[0]} {item[1].path}"


def dependency_calls(dependant: Any) -> Iterator[Any]:
    for sub in dependant.dependencies:
        yield sub.call
        yield from dependency_calls(sub)


def all_params(dependant: Any) -> Iterator[Any]:
    yield from dependant.path_params
    yield from dependant.query_params
    yield from dependant.header_params
    yield from dependant.cookie_params
    for sub in dependant.dependencies:
        yield from all_params(sub)


class UnusedSession:
    """Any database use before authentication fails the test."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"database used before authentication: {name}")


@pytest.fixture
def client() -> TestClient:
    return api_client(UnusedSession(), app_settings(SECRET))


def test_the_walk_covers_every_documented_operation(client: TestClient) -> None:
    documented = {
        (method.upper(), path.removeprefix(PREFIX))
        for path, operations in client.app.openapi()["paths"].items()
        for method in operations
    }

    assert {(m, r.path) for m, r in ROUTES} == documented
    assert len(ROUTES) == 26


def test_only_registration_login_and_health_are_public() -> None:
    public = {
        (m, r.path)
        for m, r in ROUTES
        if get_current_user not in set(dependency_calls(r.dependant))
    }

    assert public == PUBLIC


@pytest.mark.parametrize(("method", "route"), ROUTES, ids=list(map(route_id, ROUTES)))
def test_no_route_takes_a_user_id_from_the_request(
    method: str, route: APIRoute
) -> None:
    names = {param.alias for param in all_params(route.dependant)}

    assert not {name for name in names if re.search(r"user|owner", name, re.IGNORECASE)}


@pytest.mark.parametrize(
    ("method", "route"), PROTECTED, ids=list(map(route_id, PROTECTED))
)
def test_protected_bodies_reject_unknown_fields(method: str, route: APIRoute) -> None:
    for field in route.dependant.body_params:
        model = field.field_info.annotation
        assert model.model_config.get("extra") == "forbid", model.__name__


@pytest.mark.parametrize(
    ("method", "route"), PROTECTED, ids=list(map(route_id, PROTECTED))
)
def test_protected_operations_document_bearer_auth_and_401(
    client: TestClient, method: str, route: APIRoute
) -> None:
    operation = client.app.openapi()["paths"][PREFIX + route.path][method.lower()]

    assert operation["security"] == [{"HTTPBearer": []}]
    assert "401" in operation["responses"]


@pytest.mark.parametrize(
    ("method", "route"), PROTECTED, ids=list(map(route_id, PROTECTED))
)
@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer not-a-token"}, {"Authorization": "Basic eDp5"}],
    ids=["missing", "malformed", "not-bearer"],
)
def test_authentication_is_checked_before_validation_or_database_access(
    client: TestClient, method: str, route: APIRoute, headers: dict[str, str]
) -> None:
    # Invalid ids, pagination and body: a caller without valid credentials learns
    # nothing about them, and the database is never touched.
    url = re.sub(r"\{\w+\}", "not-an-id", PREFIX + route.path)

    response = client.request(
        method,
        url,
        params={"limit": "-1", "sort": "nonsense"},
        json={"user_id": 1, "unexpected": True},
        headers=headers,
    )

    assert response.status_code == 401
    assert response.json() == {
        "error": {
            "code": "UNAUTHORIZED",
            "message": "Could not validate credentials",
        }
    }
    assert response.headers["www-authenticate"] == "Bearer"
