"""Unit tests for ``PATCH /api/v1/users/me`` (no database needed).

``get_db`` is overridden with an in-memory fake session that answers lookups by id
(authentication) and by email (duplicate check) and records every write-type call.
Real-PostgreSQL behaviour is covered in test_postgres_users_me_update.py.
"""

import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import SECRET, api_client, app_settings, assert_error
from fastapi.testclient import TestClient
from sqlalchemy import Select
from sqlalchemy.exc import IntegrityError, OperationalError

from app.api.v1 import users as users_module
from app.core.dependencies import get_current_user
from app.core.security import create_access_token
from app.models import User
from app.repositories import user as user_repository
from app.schemas.profile import UpdateProfileRequest
from app.services import auth as auth_service
from app.services import user as user_service

pytestmark = pytest.mark.usefixtures("isolated_env")

URL = "/api/v1/users/me"
DB_TIME = datetime(2026, 3, 1, 12, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))
UNAUTHORIZED = {
    "error": {"code": "UNAUTHORIZED", "message": "Could not validate credentials"}
}
LEAK_MARKERS = (
    "uq_users_email",
    "duplicate key",
    "UPDATE users",
    "IntegrityError",
    "psycopg",
    "Traceback",
    "$argon2",
    "password_hash",
)
HASH = "$argon2id$original-hash"


class DbError(Exception):
    def __init__(self, sqlstate: str, constraint: str | None) -> None:
        super().__init__(f"duplicate key value violates constraint {constraint}")
        self.sqlstate = sqlstate
        self.diag = SimpleNamespace(constraint_name=constraint)


def integrity_error(sqlstate: str = "23505", constraint: str = "uq_users_email"):
    return IntegrityError(
        "UPDATE users SET email=%(email)s",
        {"email": "x"},
        DbError(sqlstate, constraint),
    )


class FakeSession:
    def __init__(self, *users: User) -> None:
        self.users = list(users)
        self.scalar_calls = 0
        self.flushes = 0
        self.commits = 0
        self.rollbacks = 0
        self.flush_error: Exception | None = None
        self.email_lookup_error: Exception | None = None

    def scalar(self, statement: Select[Any]) -> User | None:
        self.scalar_calls += 1
        (value,) = statement.compile().params.values()
        if isinstance(value, str):
            if self.email_lookup_error is not None:
                raise self.email_lookup_error
            return next((u for u in self.users if u.email == value), None)
        return next((u for u in self.users if u.id == value), None)

    def flush(self) -> None:
        self.flushes += 1
        if self.flush_error is not None:
            raise self.flush_error

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1

    @property
    def writes(self) -> tuple[int, int, int]:
        return (self.flushes, self.commits, self.rollbacks)


def make_user(user_id: int, email: str, *, is_active: bool = True) -> User:
    return User(
        id=user_id,
        name=f"User {user_id}",
        email=email,
        password_hash=HASH,
        is_active=is_active,
        created_at=DB_TIME,
        updated_at=DB_TIME,
    )


@pytest.fixture
def me() -> User:
    return make_user(7, "ada@example.com")


@pytest.fixture
def other() -> User:
    return make_user(8, "grace@example.com")


@pytest.fixture
def session(me: User, other: User) -> FakeSession:
    return FakeSession(me, other, make_user(9, "gone@example.com", is_active=False))


@pytest.fixture
def client(session: FakeSession) -> TestClient:
    return api_client(session, app_settings(SECRET))


def headers(user_id: int = 7) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user_id)}"}


def patch(client: TestClient, body: Any, user_id: int = 7):
    return client.patch(URL, json=body, headers=headers(user_id))


def assert_no_leak(response: Any) -> None:
    for marker in LEAK_MARKERS:
        assert marker not in response.text


def snapshot(user: User) -> tuple:
    return (user.name, user.email, user.password_hash, user.is_active, user.created_at)


# --- Successful updates ---------------------------------------------------------------------


def test_update_name_only(client: TestClient, session: FakeSession, me: User) -> None:
    response = patch(client, {"name": "Ada King"})

    assert response.status_code == 200
    assert response.json()["data"]["name"] == "Ada King"
    assert response.json()["data"]["email"] == "ada@example.com"
    assert (me.name, me.email) == ("Ada King", "ada@example.com")
    assert session.writes == (1, 1, 0)


def test_update_email_only(client: TestClient, session: FakeSession, me: User) -> None:
    response = patch(client, {"email": "ada.king@example.com"})

    assert response.status_code == 200
    assert response.json()["data"]["email"] == "ada.king@example.com"
    assert response.json()["data"]["name"] == "User 7"
    assert (me.name, me.email) == ("User 7", "ada.king@example.com")
    assert session.writes == (1, 1, 0)


def test_update_both_fields_in_one_transaction(
    client: TestClient, session: FakeSession, me: User
) -> None:
    response = patch(client, {"name": "Ada King", "email": "ada.king@example.com"})

    assert response.status_code == 200
    assert response.json()["data"] == {
        "id": 7,
        "name": "Ada King",
        "email": "ada.king@example.com",
        "created_at": response.json()["data"]["created_at"],
    }
    assert (me.name, me.email) == ("Ada King", "ada.king@example.com")
    assert session.writes == (1, 1, 0)


def test_email_is_normalized_and_name_trimmed(client: TestClient, me: User) -> None:
    response = patch(
        client, {"name": "  Ada King  ", "email": "  Ada.KING@Example.COM "}
    )

    assert response.status_code == 200
    assert (me.name, me.email) == ("Ada King", "ada.king@example.com")
    assert response.json()["data"]["email"] == "ada.king@example.com"


def test_response_uses_data_envelope_and_public_fields_only(client: TestClient) -> None:
    response = patch(client, {"name": "Ada King"})

    body = response.json()
    assert list(body) == ["data"]
    assert set(body["data"]) == {"id", "name", "email", "created_at"}
    parsed = datetime.fromisoformat(body["data"]["created_at"])
    assert parsed.utcoffset() == timedelta(0)
    for forbidden in ("password", "$argon2", "is_active", "updated_at"):
        assert forbidden not in response.text


def test_omitted_fields_and_account_state_remain_unchanged(
    client: TestClient, me: User
) -> None:
    before = snapshot(me)

    patch(client, {"name": "Ada King"})

    after = snapshot(me)
    assert after[1:] == before[1:]  # everything except the name
    assert after[2] == HASH


def test_current_email_again_is_a_noop(
    client: TestClient, session: FakeSession, me: User
) -> None:
    before = snapshot(me)

    response = patch(client, {"email": "ada@example.com"})

    assert response.status_code == 200
    assert response.json()["data"]["email"] == "ada@example.com"
    assert snapshot(me) == before
    assert session.writes == (0, 0, 0)
    assert session.scalar_calls == 1  # only the authentication lookup


@pytest.mark.parametrize("email", ["ADA@EXAMPLE.COM", "  Ada@Example.com  "])
def test_current_email_in_other_case_is_a_noop_not_a_duplicate(
    client: TestClient, session: FakeSession, email: str
) -> None:
    response = patch(client, {"email": email})

    assert response.status_code == 200
    assert session.writes == (0, 0, 0)


def test_current_name_again_is_a_noop(client: TestClient, session: FakeSession) -> None:
    response = patch(client, {"name": "  User 7 "})

    assert response.status_code == 200
    assert session.writes == (0, 0, 0)


def test_unchanged_fields_are_not_written_alongside_changed_ones(
    client: TestClient, session: FakeSession, me: User
) -> None:
    response = patch(client, {"name": "User 7", "email": "new@example.com"})

    assert response.status_code == 200
    assert me.email == "new@example.com"
    assert session.writes == (1, 1, 0)


def test_noop_returns_the_current_profile(client: TestClient) -> None:
    data = patch(client, {"name": "User 7", "email": "ada@example.com"}).json()["data"]

    assert (data["id"], data["name"], data["email"]) == (7, "User 7", "ada@example.com")


# --- Validation -----------------------------------------------------------------------------

BAD_BODIES = {
    "empty object": {},
    "null name": {"name": None},
    "null email": {"email": None},
    "null both": {"name": None, "email": None},
    "invalid email": {"email": "not-an-email"},
    "display-name email": {"email": "Ada <ada@example.com>"},
    "empty name": {"name": ""},
    "whitespace-only name": {"name": "   \t\n"},
    "name too long": {"name": "n" * 101},
    "email too long": {"email": "a" * 64 + "@" + "b" * 200 + ".com"},
    "name is number": {"name": 5},
    "name is list": {"name": ["Ada"]},
    "name is bool": {"name": True},
    "email is number": {"email": 5},
    "email is list": {"email": ["ada@example.com"]},
    "unknown field": {"nickname": "x"},
    "is_active only": {"is_active": False},
    "password_hash only": {"password_hash": "$argon2id$chosen"},
    "password only": {"password": "new-password-123"},
    "id only": {"id": 99},
    "created_at only": {"created_at": "2000-01-01T00:00:00Z"},
    "updated_at only": {"updated_at": "2000-01-01T00:00:00Z"},
    "valid name plus is_active": {"name": "Ada King", "is_active": False},
    "valid name plus password_hash": {"name": "Ada King", "password_hash": "x"},
    "valid name plus password": {"name": "Ada King", "password": "new-password-123"},
}


@pytest.mark.parametrize("body", BAD_BODIES.values(), ids=BAD_BODIES.keys())
def test_invalid_body_is_rejected_without_changes(
    client: TestClient, session: FakeSession, me: User, body: Any
) -> None:
    before = snapshot(me)

    response = patch(client, body)

    error = assert_error(response, 422, "VALIDATION_ERROR")
    assert error["message"] == "Request validation failed."
    assert snapshot(me) == before
    assert session.writes == (0, 0, 0)
    assert session.scalar_calls == 1  # authentication only; no duplicate lookup


def test_missing_body_is_rejected(client: TestClient) -> None:
    response = client.patch(URL, headers=headers())

    assert_error(response, 422, "VALIDATION_ERROR")


def test_malformed_json_is_rejected(client: TestClient) -> None:
    response = client.patch(
        URL,
        content="{not json",
        headers={**headers(), "Content-Type": "application/json"},
    )

    assert_error(response, 422, "VALIDATION_ERROR")


@pytest.mark.parametrize("body", ["[]", '"text"', "null", "123", "true"])
def test_non_object_json_is_rejected(client: TestClient, body: str) -> None:
    response = client.patch(
        URL, content=body, headers={**headers(), "Content-Type": "application/json"}
    )

    assert_error(response, 422, "VALIDATION_ERROR")


def test_values_at_the_limits_are_accepted(client: TestClient) -> None:
    longest_email = "a" * 64 + "@" + ".".join(["b" * 63, "c" * 63, "d" * 57]) + ".com"

    response = patch(client, {"name": "n" * 100, "email": longest_email})

    assert response.status_code == 200
    assert len(response.json()["data"]["name"]) == 100


def test_validation_error_does_not_echo_input(client: TestClient) -> None:
    response = patch(
        client, {"email": "secret-not-email", "password": "hunter2-hunter2"}
    )

    assert response.status_code == 422
    assert "hunter2" not in response.text
    assert "secret-not-email" not in response.text


def test_schema_tracks_which_fields_were_supplied() -> None:
    request = UpdateProfileRequest(name=" Ada ")

    assert request.model_fields_set == {"name"}
    assert request.name == "Ada"
    assert request.model_dump(exclude_unset=True) == {"name": "Ada"}


# --- Duplicate email ----------------------------------------------------------------------------


def test_email_of_another_user_returns_409(
    client: TestClient, session: FakeSession, me: User
) -> None:
    response = patch(client, {"email": "grace@example.com"})

    error = assert_error(response, 409, "EMAIL_ALREADY_REGISTERED")
    assert error["message"] == "An account with this email already exists."
    assert me.email == "ada@example.com"
    assert session.writes == (0, 0, 1)  # rolled back once, nothing written


@pytest.mark.parametrize(
    "email", ["GRACE@EXAMPLE.COM", "  Grace@Example.com ", "gRaCe@exAMPLE.com"]
)
def test_duplicate_detection_is_case_and_whitespace_insensitive(
    client: TestClient, email: str
) -> None:
    assert_error(patch(client, {"email": email}), 409, "EMAIL_ALREADY_REGISTERED")


def test_duplicate_email_blocks_the_name_change_too(
    client: TestClient, me: User
) -> None:
    response = patch(client, {"name": "Ada King", "email": "grace@example.com"})

    assert response.status_code == 409
    assert me.name == "User 7"


def test_lost_race_on_unique_constraint_returns_409_after_rollback(
    client: TestClient, session: FakeSession
) -> None:
    """The up-front check passes, then the unique constraint fires."""
    session.flush_error = integrity_error()

    response = patch(client, {"email": "fresh@example.com"})

    assert_error(response, 409, "EMAIL_ALREADY_REGISTERED")
    assert session.writes == (1, 0, 1)
    assert_no_leak(response)


def test_unrelated_integrity_error_is_a_generic_500_after_rollback(
    client: TestClient, session: FakeSession
) -> None:
    session.flush_error = integrity_error("23514", "ck_users_something")

    response = patch(client, {"name": "Ada King"})

    error = assert_error(response, 500, "INTERNAL_SERVER_ERROR")
    assert error["message"] == "An unexpected error occurred."
    assert session.writes == (1, 0, 1)
    assert_no_leak(response)


def test_unique_violation_of_another_constraint_is_not_a_duplicate_email(
    client: TestClient, session: FakeSession
) -> None:
    session.flush_error = integrity_error("23505", "pk_users")

    assert_error(patch(client, {"name": "Ada King"}), 500, "INTERNAL_SERVER_ERROR")
    assert session.rollbacks == 1


def test_email_lookup_failure_rolls_back_and_leaks_nothing(
    client: TestClient, session: FakeSession
) -> None:
    session.email_lookup_error = OperationalError(
        "SELECT ...", {}, Exception("connection to db:5432 refused")
    )

    response = patch(client, {"email": "fresh@example.com"})

    assert_error(response, 500, "INTERNAL_SERVER_ERROR")
    assert session.writes == (0, 0, 1)
    assert "db:5432" not in response.text


def test_unexpected_flush_failure_rolls_back_and_leaks_nothing(
    client: TestClient, session: FakeSession
) -> None:
    session.flush_error = RuntimeError("disk exploded at /var/lib/pg")

    response = patch(client, {"name": "Ada King"})

    assert_error(response, 500, "INTERNAL_SERVER_ERROR")
    assert session.rollbacks == 1
    assert "/var/lib" not in response.text


# --- Authentication -----------------------------------------------------------------------------------


def assert_unauthorized(response: Any, session: FakeSession) -> None:
    assert response.status_code == 401
    assert response.json() == UNAUTHORIZED
    assert response.headers["www-authenticate"] == "Bearer"
    assert session.writes == (0, 0, 0)


def test_missing_token(client: TestClient, session: FakeSession) -> None:
    assert_unauthorized(client.patch(URL, json={"name": "X"}), session)


@pytest.mark.parametrize("header", ["Bearer", "Basic dXNlcjpwYXNz", "Token abc"])
def test_malformed_authorization_header(
    client: TestClient, session: FakeSession, header: str
) -> None:
    response = client.patch(URL, json={"name": "X"}, headers={"Authorization": header})

    assert_unauthorized(response, session)


def test_invalid_token(client: TestClient, session: FakeSession) -> None:
    response = client.patch(
        URL, json={"name": "X"}, headers={"Authorization": "Bearer garbage.token.x"}
    )

    assert_unauthorized(response, session)


def test_expired_token(client: TestClient, session: FakeSession) -> None:
    token = create_access_token(7, expires_delta=timedelta(seconds=-10))

    response = client.patch(
        URL, json={"name": "X"}, headers={"Authorization": f"Bearer {token}"}
    )

    assert_unauthorized(response, session)


def test_token_for_nonexistent_user(client: TestClient, session: FakeSession) -> None:
    assert_unauthorized(patch(client, {"name": "X"}, user_id=999), session)


def test_inactive_user_cannot_update(client: TestClient, session: FakeSession) -> None:
    response = patch(client, {"name": "Hacked"}, user_id=9)

    assert_unauthorized(response, session)
    assert session.users[2].name == "User 9"


def test_authentication_is_checked_before_the_body(
    client: TestClient, session: FakeSession
) -> None:
    assert_unauthorized(client.patch(URL, json={"is_active": False}), session)


def test_only_the_authenticated_user_is_updated(
    client: TestClient, me: User, other: User
) -> None:
    before_other = snapshot(other)

    patch(client, {"name": "Ada King"}, user_id=7)

    assert me.name == "Ada King"
    assert snapshot(other) == before_other


def test_a_user_id_in_the_request_cannot_redirect_the_update(
    client: TestClient, me: User, other: User
) -> None:
    before_other = snapshot(other)

    response = client.patch(
        f"{URL}?user_id=8&id=8", json={"name": "Ada King"}, headers=headers(7)
    )

    assert response.status_code == 200
    assert me.name == "Ada King"
    assert snapshot(other) == before_other


# --- Architecture and persistence -------------------------------------------------------------------------


def patch_route() -> Any:
    (route,) = [
        r
        for r in users_module.router.routes
        if r.path == "/users/me" and "PATCH" in r.methods
    ]
    return route


def test_route_uses_the_existing_get_current_user_dependency() -> None:
    calls = [dependency.call for dependency in patch_route().dependant.dependencies]

    assert get_current_user in calls


def test_route_does_not_query_the_repository_or_end_transactions() -> None:
    tree = ast.parse(Path(users_module.__file__).read_text(encoding="utf-8"))
    (handler,) = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "update_current_user"
    ]
    names = {n.id for n in ast.walk(handler) if isinstance(n, ast.Name)}
    called = {
        n.func.attr
        for n in ast.walk(handler)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
    }

    assert "user_repository" not in names
    assert not called & {"commit", "rollback", "flush", "add", "execute", "scalar"}


def test_route_delegates_to_the_service(
    client: TestClient, session: FakeSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict[str, Any]] = []

    def fake_update(db: Any, user: User, **kwargs: Any) -> User:
        calls.append({"db": db, "user": user, **kwargs})
        return user

    monkeypatch.setattr(user_service, "update_profile", fake_update)

    response = patch(client, {"name": "Ada King"})

    assert response.status_code == 200
    ((call,),) = [calls]
    assert call["db"] is session
    assert call["user"].id == 7
    assert (call["name"], call["email"]) == ("Ada King", None)
    assert session.writes == (0, 0, 0)  # the route itself writes nothing


def test_repository_update_flushes_but_never_commits_or_rolls_back(
    session: FakeSession, me: User
) -> None:
    user_repository.update_profile(session, me, name="New", email="new@example.com")

    assert (me.name, me.email) == ("New", "new@example.com")
    assert session.writes == (1, 0, 0)


def test_repository_update_cannot_touch_other_fields(
    session: FakeSession, me: User
) -> None:
    with pytest.raises(TypeError):
        user_repository.update_profile(session, me, is_active=False)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        user_repository.update_profile(session, me, password_hash="x")  # type: ignore[call-arg]


def test_service_owns_commit_and_rollback(session: FakeSession, me: User) -> None:
    user_service.update_profile(session, me, name="Ada King")
    assert session.writes == (1, 1, 0)

    session.flush_error = RuntimeError("boom")
    with pytest.raises(RuntimeError):
        user_service.update_profile(session, me, name="Again")
    assert session.writes == (2, 1, 1)


def test_service_reraises_unrelated_integrity_error_after_rollback(
    session: FakeSession, me: User
) -> None:
    error = integrity_error("23514", "ck_users_something")
    session.flush_error = error

    with pytest.raises(IntegrityError) as excinfo:
        user_service.update_profile(session, me, name="Ada King")

    assert excinfo.value is error
    assert (session.commits, session.rollbacks) == (0, 1)


def test_service_translates_a_lost_race_without_chaining(
    session: FakeSession, me: User
) -> None:
    session.flush_error = integrity_error()

    with pytest.raises(auth_service.EmailAlreadyRegisteredError) as excinfo:
        user_service.update_profile(session, me, email="fresh@example.com")

    assert session.rollbacks == 1
    assert excinfo.value.__cause__ is None
    assert excinfo.value.__suppress_context__ is True


def test_service_noop_does_not_write_or_end_the_transaction(
    session: FakeSession, me: User
) -> None:
    result = user_service.update_profile(
        session, me, name="User 7", email="ADA@example.com"
    )

    assert result is me
    assert session.writes == (0, 0, 0)


def test_get_users_me_still_works_and_other_endpoints_are_unaffected(
    client: TestClient,
) -> None:
    assert client.get(URL, headers=headers()).json()["data"]["id"] == 7
    assert client.get("/api/v1/health").json() == {"status": "ok"}


def test_openapi_documents_patch(client: TestClient) -> None:
    operation = client.app.openapi()["paths"][URL]["patch"]
    responses = operation["responses"]

    assert set(responses) == {"200", "401", "409", "422"}
    assert responses["200"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "DataResponse_UserPublic_"
    )
    for code in ("401", "409", "422"):
        schema = responses[code]["content"]["application/json"]["schema"]
        assert schema == {"$ref": "#/components/schemas/ErrorResponse"}
    assert operation["security"] == [{"HTTPBearer": []}]
    request_schema = client.app.openapi()["components"]["schemas"][
        "UpdateProfileRequest"
    ]
    assert set(request_schema["properties"]) == {"name", "email"}
    assert request_schema["additionalProperties"] is False
