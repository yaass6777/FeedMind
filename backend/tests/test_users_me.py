"""Unit tests for ``GET /api/v1/users/me`` (no database needed).

``get_db`` is overridden with a fake session that counts every call, so the tests
can prove the only database access is the lookup done by ``get_current_user``.
"""

import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from conftest import CORS, DB_URL, SECRET, FakeSession, api_client, app_settings, bearer
from fastapi.testclient import TestClient

from app.api.v1 import users as users_module
from app.core.config import Settings
from app.core.dependencies import get_current_user
from app.core.security import create_access_token
from app.models import User
from app.repositories import user as user_repository

pytestmark = pytest.mark.usefixtures("isolated_env")

URL = "/api/v1/users/me"
DB_TIME = datetime(2026, 3, 1, 12, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))
EXPECTED_DETAIL = {
    "error": {"code": "UNAUTHORIZED", "message": "Could not validate credentials"}
}


def make_user(user_id: int, *, is_active: bool = True) -> User:
    return User(
        id=user_id,
        name="Ada Lovelace",
        email="ada@example.com",
        password_hash="$argon2id$secret-hash",
        is_active=is_active,
        created_at=DB_TIME,
        updated_at=DB_TIME,
    )


@pytest.fixture
def session() -> FakeSession:
    return FakeSession(make_user(7), make_user(8, is_active=False))


@pytest.fixture
def client(session: FakeSession) -> TestClient:
    return api_client(session, app_settings(SECRET))


def assert_unauthorized(response: Any) -> None:
    assert response.status_code == 401
    assert response.json() == EXPECTED_DETAIL
    assert response.headers["www-authenticate"] == "Bearer"


# --- Success -------------------------------------------------------------------------


def test_valid_token_returns_the_current_user(client: TestClient) -> None:
    response = client.get(URL, headers=bearer(create_access_token(7)))

    assert response.status_code == 200
    body = response.json()
    assert list(body) == ["data"]
    assert set(body["data"]) == {"id", "name", "email", "created_at"}
    assert body["data"]["id"] == 7
    assert body["data"]["name"] == "Ada Lovelace"
    assert body["data"]["email"] == "ada@example.com"


def test_created_at_is_iso_8601_utc(client: TestClient) -> None:
    created_at = client.get(URL, headers=bearer(create_access_token(7))).json()["data"][
        "created_at"
    ]

    parsed = datetime.fromisoformat(created_at)
    assert parsed.utcoffset() == timedelta(0)
    assert parsed == DB_TIME


def test_response_has_no_hash_or_internal_fields(client: TestClient) -> None:
    text = client.get(URL, headers=bearer(create_access_token(7))).text

    for forbidden in ("password", "$argon2", "secret-hash", "is_active", "updated_at"):
        assert forbidden not in text


def test_openapi_documents_the_endpoint(client: TestClient) -> None:
    operation = client.app.openapi()["paths"][URL]["get"]
    responses = operation["responses"]

    assert set(responses) == {"200", "401"}
    assert responses["200"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "DataResponse_UserPublic_"
    )
    assert responses["401"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ErrorResponse"
    }
    assert operation["security"] == [{"HTTPBearer": []}]
    assert "delete" not in client.app.openapi()["paths"][URL]  # no account deletion


# --- Authentication failures -----------------------------------------------------------


def test_missing_authorization_header(client: TestClient) -> None:
    assert_unauthorized(client.get(URL))


@pytest.mark.parametrize(
    "header", ["Bearer", "Bearer ", "Basic dXNlcjpwYXNz", "Token abc", "abc.def.ghi"]
)
def test_malformed_authorization_header(client: TestClient, header: str) -> None:
    assert_unauthorized(client.get(URL, headers={"Authorization": header}))


def test_invalid_token(client: TestClient) -> None:
    assert_unauthorized(client.get(URL, headers=bearer("garbage.token.value")))


def test_expired_token(client: TestClient) -> None:
    token = create_access_token(7, expires_delta=timedelta(seconds=-10))

    assert_unauthorized(client.get(URL, headers=bearer(token)))


def test_token_signed_with_another_key(client: TestClient) -> None:
    other = Settings(secret_key="o" * 40, database_url=DB_URL, cors_origins=CORS)

    token = create_access_token(7, settings=other)

    assert_unauthorized(client.get(URL, headers=bearer(token)))


def test_token_for_nonexistent_user(client: TestClient) -> None:
    assert_unauthorized(client.get(URL, headers=bearer(create_access_token(999))))


def test_token_for_inactive_user(client: TestClient) -> None:
    assert_unauthorized(client.get(URL, headers=bearer(create_access_token(8))))


def test_inactive_user_gets_no_profile_data(client: TestClient) -> None:
    text = client.get(URL, headers=bearer(create_access_token(8))).text

    assert "ada@example.com" not in text


# --- Architecture and read-only behaviour ------------------------------------------------


def test_route_uses_the_existing_get_current_user_dependency(
    client: TestClient,
) -> None:
    (route,) = [
        r
        for r in users_module.router.routes
        if r.path == "/users/me" and "GET" in r.methods
    ]

    calls = [dependency.call for dependency in route.dependant.dependencies]
    assert get_current_user in calls


def test_only_the_dependency_touches_the_database(
    client: TestClient, session: FakeSession
) -> None:
    response = client.get(URL, headers=bearer(create_access_token(7)))

    assert response.status_code == 200
    assert session.scalar_calls == 1  # the lookup inside get_current_user
    assert (session.commits, session.rollbacks, session.other_calls) == (0, 0, [])


def test_route_never_uses_the_repository(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the route must not query users itself")

    monkeypatch.setattr(user_repository, "get_by_email", forbidden)
    monkeypatch.setattr(user_repository, "create", forbidden)

    assert client.get(URL, headers=bearer(create_access_token(7))).status_code == 200


def test_get_route_has_no_database_or_repository_access() -> None:
    """Only the GET handler is inspected: the PATCH handler in the same module
    legitimately calls a service."""
    tree = ast.parse(Path(users_module.__file__).read_text(encoding="utf-8"))
    (handler,) = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "read_current_user"
    ]
    called = {
        node.func.attr
        for node in ast.walk(handler)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    names = {node.id for node in ast.walk(handler) if isinstance(node, ast.Name)}

    assert not names & {"user_repository", "auth_service", "user_service", "db"}
    assert not called & {
        "commit",
        "rollback",
        "flush",
        "add",
        "execute",
        "scalar",
        "scalars",
    }


def test_repeated_requests_do_not_change_the_user(
    client: TestClient, session: FakeSession
) -> None:
    user = session.users[0]
    before = (
        user.name,
        user.email,
        user.password_hash,
        user.is_active,
        user.updated_at,
    )

    for _ in range(3):
        client.get(URL, headers=bearer(create_access_token(7)))

    assert (
        user.name,
        user.email,
        user.password_hash,
        user.is_active,
        user.updated_at,
    ) == before


def test_unsupported_methods_are_not_allowed(client: TestClient) -> None:
    for method in ("post", "put", "delete"):
        response = getattr(client, method)(URL, headers=bearer(create_access_token(7)))
        assert response.status_code == 405


def test_health_is_unchanged(client: TestClient) -> None:
    assert client.get("/api/v1/health").json() == {"status": "ok"}
