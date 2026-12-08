"""Unit tests for ``POST /api/v1/auth/register`` (no database needed).

``get_db`` is overridden with an in-memory fake session that records every
interaction, so the tests can assert exactly what the service committed or
rolled back. Real-PostgreSQL behaviour is covered in test_postgres_registration.py.
"""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import SECRET, api_client, app_settings, assert_error
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import Select
from sqlalchemy.exc import IntegrityError, OperationalError

from app import main
from app.core import config
from app.core.config import Settings
from app.core.security import verify_password
from app.models import User
from app.repositories import user as user_repository
from app.schemas.auth import RegisterRequest
from app.schemas.user import UserPublic
from app.services import auth as auth_service

URL = "/api/v1/auth/register"
VALID = {
    "name": "Ada Lovelace",
    "email": "ada@example.com",
    "password": "correct-horse",
}
DB_TIME = datetime(2026, 3, 1, 12, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))
LEAK_MARKERS = (
    "uq_users_email",
    "duplicate key",
    "INSERT INTO",
    "IntegrityError",
    "psycopg",
    "Traceback",
    "$argon2",
    "password_hash",
)


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[pytest.MonkeyPatch]:
    for name in ("APP_NAME", "APP_ENV", "DEBUG", "SECRET_KEY", "DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    config.get_settings.cache_clear()
    main._default_app.cache_clear()
    yield monkeypatch
    config.get_settings.cache_clear()
    main._default_app.cache_clear()


class DbError(Exception):
    """Stands in for psycopg's error: carries SQLSTATE and constraint name."""

    def __init__(self, sqlstate: str, constraint: str | None) -> None:
        super().__init__(f"duplicate key value violates constraint {constraint}")
        self.sqlstate = sqlstate
        self.diag = SimpleNamespace(constraint_name=constraint)


def integrity_error(sqlstate: str = "23505", constraint: str = "uq_users_email"):
    return IntegrityError(
        "INSERT INTO users (password_hash) VALUES (%(password_hash)s)",
        {"password_hash": "$argon2-secret"},
        DbError(sqlstate, constraint),
    )


class FakeSession:
    """Just enough Session for the registration flow; records what happens."""

    def __init__(self) -> None:
        self.users: list[User] = []
        self.pending: list[User] = []
        self.flush_error: Exception | None = None
        self.scalar_error: Exception | None = None
        self.scalar_calls = 0
        self.flushes = 0
        self.commits = 0
        self.rollbacks = 0

    def scalar(self, statement: Select[Any]) -> User | None:
        self.scalar_calls += 1
        if self.scalar_error is not None:
            raise self.scalar_error
        (email,) = statement.compile().params.values()
        return next((user for user in self.users if user.email == email), None)

    def add(self, user: User) -> None:
        self.pending.append(user)

    def flush(self) -> None:
        self.flushes += 1
        if self.flush_error is not None:
            raise self.flush_error
        for user in self.pending:
            if user.id is None:
                user.id = len(self.users) + self.pending.index(user) + 1
            user.is_active = True
            user.created_at = DB_TIME
            user.updated_at = DB_TIME

    def commit(self) -> None:
        self.commits += 1
        self.users.extend(self.pending)
        self.pending.clear()

    def rollback(self) -> None:
        self.rollbacks += 1
        self.pending.clear()

    def seed(self, email: str) -> User:
        user = User(
            id=100 + len(self.users),
            name="Existing",
            email=email,
            password_hash="x",
            is_active=True,
            created_at=DB_TIME,
        )
        self.users.append(user)
        return user


@pytest.fixture
def session() -> FakeSession:
    return FakeSession()


@pytest.fixture
def client(session: FakeSession) -> TestClient:
    return api_client(session, app_settings(SECRET))


def register(client: TestClient, **overrides: Any):
    return client.post(URL, json={**VALID, **overrides})


def assert_no_leak(response: Any) -> None:
    for marker in LEAK_MARKERS:
        assert marker not in response.text


# --- Successful registration -------------------------------------------------------


def test_valid_registration_returns_201_with_data_envelope(
    client: TestClient,
) -> None:
    response = register(client)

    assert response.status_code == 201
    body = response.json()
    assert list(body) == ["data"]
    assert set(body["data"]) == {"id", "name", "email", "created_at"}
    assert body["data"]["id"] == 1
    assert body["data"]["name"] == "Ada Lovelace"
    assert body["data"]["email"] == "ada@example.com"


def test_created_at_is_iso_8601_in_utc(client: TestClient) -> None:
    created_at = register(client).json()["data"]["created_at"]

    parsed = datetime.fromisoformat(created_at)
    assert parsed.utcoffset() == timedelta(0)
    assert parsed == DB_TIME  # same instant, expressed in UTC


def test_password_is_stored_as_an_argon2_hash(
    client: TestClient, session: FakeSession
) -> None:
    register(client)

    (stored,) = session.users
    assert stored.password_hash != VALID["password"]
    assert VALID["password"] not in stored.password_hash
    assert stored.password_hash.startswith("$argon2")
    assert verify_password(VALID["password"], stored.password_hash)


def test_response_never_contains_password_or_hash(client: TestClient) -> None:
    response = register(client)

    assert response.status_code == 201
    assert VALID["password"] not in response.text
    for forbidden in ("password", "password_hash", "$argon2", "is_active"):
        assert forbidden not in response.text


def test_email_is_normalized_before_storage_and_in_response(
    client: TestClient, session: FakeSession
) -> None:
    response = register(client, email="  Ada.Lovelace@Example.COM  ")

    assert response.json()["data"]["email"] == "ada.lovelace@example.com"
    assert session.users[0].email == "ada.lovelace@example.com"


def test_name_is_trimmed_and_password_is_not(
    client: TestClient, session: FakeSession
) -> None:
    register(client, name="  Ada  ", password="  spaced password  ")

    (stored,) = session.users
    assert stored.name == "Ada"
    assert verify_password("  spaced password  ", stored.password_hash)
    assert not verify_password("spaced password", stored.password_hash)


def test_extra_fields_cannot_set_account_state(
    client: TestClient, session: FakeSession
) -> None:
    register(client, is_active=False, id=999, password_hash="chosen-by-client")

    (stored,) = session.users
    assert stored.id != 999
    assert stored.is_active is True
    assert stored.password_hash != "chosen-by-client"


def test_successful_registration_commits_exactly_once(
    client: TestClient, session: FakeSession
) -> None:
    register(client)

    assert (session.flushes, session.commits, session.rollbacks) == (1, 1, 0)


def test_registration_is_public_and_needs_no_token(client: TestClient) -> None:
    response = client.post(URL, json=VALID)  # no Authorization header

    assert response.status_code == 201
    operation = client.app.openapi()["paths"][URL]["post"]
    assert "security" not in operation


def test_each_registration_gets_its_own_id(client: TestClient) -> None:
    first = register(client, email="one@example.com").json()["data"]["id"]
    second = register(client, email="two@example.com").json()["data"]["id"]

    assert first != second


# --- Validation ---------------------------------------------------------------------


@pytest.mark.parametrize("field", ["name", "email", "password"])
def test_missing_required_field_is_rejected(client: TestClient, field: str) -> None:
    payload = {key: value for key, value in VALID.items() if key != field}

    response = client.post(URL, json=payload)

    error = assert_error(response, 422, "VALIDATION_ERROR")
    assert error["message"] == "Request validation failed."


@pytest.mark.parametrize(
    "email",
    [
        "",
        "   ",
        "plainaddress",
        "@example.com",
        "ada@",
        "ada@@example.com",
        "ada example@example.com",
        "ada@localhost",
        "ada@example",
        "Ada <ada@example.com>",
        "<ada@example.com>",
        "ada@exa mple.com",
        None,
        123,
        ["ada@example.com"],
    ],
)
def test_invalid_email_is_rejected(client: TestClient, email: object) -> None:
    assert_error(register(client, email=email), 422, "VALIDATION_ERROR")


@pytest.mark.parametrize("name", ["", "   ", "\t\n", "x" * 101, None, 5, ["Ada"]])
def test_invalid_name_is_rejected(client: TestClient, name: object) -> None:
    assert_error(register(client, name=name), 422, "VALIDATION_ERROR")


@pytest.mark.parametrize(
    "password", ["", "short", "1234567", "x" * 129, None, 12345678]
)
def test_invalid_password_is_rejected(client: TestClient, password: object) -> None:
    assert_error(register(client, password=password), 422, "VALIDATION_ERROR")


def test_values_at_the_field_limits_are_accepted(client: TestClient) -> None:
    longest_email = "a" * 64 + "@" + ".".join(["b" * 63, "c" * 63, "d" * 57]) + ".com"
    assert len(longest_email) == 254  # the longest address a validator accepts

    response = register(client, name="n" * 100, email=longest_email, password="p" * 128)

    assert response.status_code == 201
    assert len(response.json()["data"]["name"]) == 100


def test_email_above_the_database_limit_is_rejected(client: TestClient) -> None:
    too_long = (
        "a" * 64 + "@" + ".".join(["b" * 63, "c" * 63, "d" * 63, "e" * 63]) + ".com"
    )
    assert len(too_long) > 255

    assert_error(register(client, email=too_long), 422, "VALIDATION_ERROR")


def test_minimum_length_password_is_accepted(client: TestClient) -> None:
    assert register(client, password="12345678").status_code == 201


def test_invalid_json_is_rejected(client: TestClient) -> None:
    response = client.post(
        URL, content="{not json", headers={"Content-Type": "application/json"}
    )

    assert_error(response, 422, "VALIDATION_ERROR")


@pytest.mark.parametrize("body", ["[]", '"text"', "null", "123"])
def test_non_object_json_is_rejected(client: TestClient, body: str) -> None:
    response = client.post(
        URL, content=body, headers={"Content-Type": "application/json"}
    )

    assert_error(response, 422, "VALIDATION_ERROR")


def test_empty_body_is_rejected(client: TestClient) -> None:
    assert_error(client.post(URL), 422, "VALIDATION_ERROR")


def test_invalid_requests_never_touch_the_database(
    client: TestClient, session: FakeSession
) -> None:
    register(client, email="nope")
    register(client, name="")
    register(client, password="x")

    assert session.scalar_calls == 0
    assert (session.flushes, session.commits, session.rollbacks) == (0, 0, 0)


def test_validation_error_does_not_echo_the_password(client: TestClient) -> None:
    response = register(client, email="not-an-email", password="hunter2-hunter2")

    assert response.status_code == 422
    assert "hunter2" not in response.text
    assert "not-an-email" not in response.text


def test_only_post_is_allowed(client: TestClient) -> None:
    assert_error(client.get(URL), 405, "METHOD_NOT_ALLOWED")


# --- Duplicate registration ------------------------------------------------------------


def test_registering_an_existing_email_returns_409(
    client: TestClient, session: FakeSession
) -> None:
    session.seed("ada@example.com")

    response = register(client)

    error = assert_error(response, 409, "EMAIL_ALREADY_REGISTERED")
    assert error["message"] == "An account with this email already exists."
    assert list(error) == ["code", "message"]


@pytest.mark.parametrize(
    "email",
    ["ADA@EXAMPLE.COM", "Ada@Example.com", "  ada@example.com  ", "aDa@exAMPLE.com"],
)
def test_email_differing_in_case_or_whitespace_is_a_duplicate(
    client: TestClient, session: FakeSession, email: str
) -> None:
    session.seed("ada@example.com")

    assert_error(register(client, email=email), 409, "EMAIL_ALREADY_REGISTERED")
    assert len(session.users) == 1


def test_duplicate_found_up_front_creates_nothing_and_rolls_back_once(
    client: TestClient, session: FakeSession
) -> None:
    session.seed("ada@example.com")

    register(client)

    assert (session.flushes, session.commits, session.rollbacks) == (0, 0, 1)


def test_second_registration_of_same_email_is_rejected(
    client: TestClient, session: FakeSession
) -> None:
    first = register(client)
    second = register(client, email="ADA@example.com", name="Someone Else")

    assert first.status_code == 201
    assert_error(second, 409, "EMAIL_ALREADY_REGISTERED")
    assert len(session.users) == 1
    assert session.users[0].name == "Ada Lovelace"


def test_race_lost_to_unique_constraint_returns_409_after_rollback(
    client: TestClient, session: FakeSession
) -> None:
    """Pre-check passes (no row yet), then the unique constraint fires."""
    session.flush_error = integrity_error()

    response = register(client)

    assert_error(response, 409, "EMAIL_ALREADY_REGISTERED")
    assert (session.commits, session.rollbacks) == (0, 1)
    assert session.users == []
    assert_no_leak(response)


def test_unrelated_integrity_error_is_a_generic_500_after_rollback(
    client: TestClient, session: FakeSession
) -> None:
    session.flush_error = integrity_error("23514", "ck_users_something")

    response = register(client)

    error = assert_error(response, 500, "INTERNAL_SERVER_ERROR")
    assert error["message"] == "An unexpected error occurred."
    assert (session.commits, session.rollbacks) == (0, 1)
    assert_no_leak(response)


def test_unique_violation_of_another_constraint_is_not_reported_as_duplicate(
    client: TestClient, session: FakeSession
) -> None:
    session.flush_error = integrity_error("23505", "pk_users")

    assert_error(register(client), 500, "INTERNAL_SERVER_ERROR")
    assert session.rollbacks == 1


def test_unexpected_failure_rolls_back_and_leaks_nothing(
    client: TestClient, session: FakeSession
) -> None:
    session.flush_error = RuntimeError("connection to db:5432 refused")

    response = register(client)

    assert_error(response, 500, "INTERNAL_SERVER_ERROR")
    assert (session.commits, session.rollbacks) == (0, 1)
    assert "db:5432" not in response.text


# --- Transaction ownership ---------------------------------------------------------------


def test_service_owns_commit(session: FakeSession) -> None:
    user = auth_service.register_user(
        session, name="Ada", email=" Ada@Example.com ", password="correct-horse"
    )

    assert user.email == "ada@example.com"
    assert session.commits == 1


def test_service_rolls_back_when_the_duplicate_is_found_up_front(
    session: FakeSession,
) -> None:
    session.seed("ada@example.com")

    with pytest.raises(auth_service.EmailAlreadyRegisteredError):
        auth_service.register_user(
            session, name="Ada", email="ADA@example.com", password="correct-horse"
        )

    assert (session.flushes, session.commits, session.rollbacks) == (0, 0, 1)


def test_service_rolls_back_and_reraises_a_failed_email_lookup(
    session: FakeSession,
) -> None:
    lookup_error = OperationalError("SELECT ...", {}, Exception("connection lost"))
    session.scalar_error = lookup_error

    with pytest.raises(OperationalError) as excinfo:
        auth_service.register_user(
            session, name="Ada", email="ada@example.com", password="correct-horse"
        )

    assert excinfo.value is lookup_error
    assert (session.flushes, session.commits, session.rollbacks) == (0, 0, 1)


def test_service_rolls_back_and_reraises_a_password_hashing_failure(
    session: FakeSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    hashing_error = RuntimeError("hasher unavailable")

    def failing_hash(password: str) -> str:
        raise hashing_error

    monkeypatch.setattr(auth_service, "hash_password", failing_hash)

    with pytest.raises(RuntimeError) as excinfo:
        auth_service.register_user(
            session, name="Ada", email="ada@example.com", password="correct-horse"
        )

    assert excinfo.value is hashing_error
    assert session.scalar_calls == 1  # the duplicate check ran before hashing
    assert (session.flushes, session.commits, session.rollbacks) == (0, 0, 1)


def test_service_reraises_non_duplicate_integrity_errors_after_rollback(
    session: FakeSession,
) -> None:
    error = integrity_error("23514", "ck_users_something")
    session.flush_error = error

    with pytest.raises(IntegrityError) as excinfo:
        auth_service.register_user(
            session, name="Ada", email="ada@example.com", password="correct-horse"
        )

    assert excinfo.value is error
    assert (session.commits, session.rollbacks) == (0, 1)


def test_failed_email_lookup_is_a_generic_500_after_rollback(
    client: TestClient, session: FakeSession
) -> None:
    session.scalar_error = OperationalError("SELECT ...", {}, Exception("db:5432 down"))

    response = register(client)

    assert_error(response, 500, "INTERNAL_SERVER_ERROR")
    assert (session.commits, session.rollbacks) == (0, 1)
    assert "db:5432" not in response.text


def test_password_hashing_failure_is_a_generic_500_after_rollback(
    client: TestClient, session: FakeSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing_hash(password: str) -> str:
        raise RuntimeError("hasher exploded for correct-horse")

    monkeypatch.setattr(auth_service, "hash_password", failing_hash)

    response = register(client)

    assert_error(response, 500, "INTERNAL_SERVER_ERROR")
    assert (session.commits, session.rollbacks) == (0, 1)
    assert "correct-horse" not in response.text


def test_service_rolls_back_and_translates_a_lost_race(session: FakeSession) -> None:
    session.flush_error = integrity_error()

    with pytest.raises(auth_service.EmailAlreadyRegisteredError) as excinfo:
        auth_service.register_user(
            session, name="Ada", email="ada@example.com", password="correct-horse"
        )

    assert session.rollbacks == 1
    assert excinfo.value.__cause__ is None
    assert excinfo.value.__suppress_context__ is True


def test_repository_never_commits_or_rolls_back(session: FakeSession) -> None:
    created = user_repository.create(
        session, name="Ada", email="ada@example.com", password_hash="hash"
    )
    found = user_repository.get_by_email(session, "nobody@example.com")

    assert created.id is not None
    assert found is None
    assert (session.flushes, session.commits, session.rollbacks) == (1, 0, 0)


def test_route_does_not_commit_or_roll_back_on_its_own(
    client: TestClient, session: FakeSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the service stubbed out, the route performs no transaction calls."""
    stub_user = User(
        id=1, name="Ada", email="ada@example.com", password_hash="x", created_at=DB_TIME
    )
    monkeypatch.setattr(auth_service, "register_user", lambda db, **kwargs: stub_user)

    response = register(client)

    assert response.status_code == 201
    assert (session.commits, session.rollbacks) == (0, 0)


# --- Schemas ---------------------------------------------------------------------------------


def test_register_request_trims_name_and_email() -> None:
    request = RegisterRequest(
        name="  Ada ", email=" ada@example.com ", password="12345678"
    )

    assert request.name == "Ada"
    assert request.email == "ada@example.com"


def test_public_user_exposes_only_public_fields() -> None:
    user = User(
        id=3,
        name="Ada",
        email="ada@example.com",
        password_hash="$argon2id$secret",
        is_active=True,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )

    dumped = UserPublic.model_validate(user).model_dump()

    assert set(dumped) == {"id", "name", "email", "created_at"}
    assert set(UserPublic.model_fields) == {"id", "name", "email", "created_at"}


def test_register_request_rejects_bad_input_with_validation_error() -> None:
    with pytest.raises(ValidationError):
        RegisterRequest(name="", email="x", password="y")


# --- OpenAPI -------------------------------------------------------------------------------------


def test_openapi_documents_success_and_error_responses(client: TestClient) -> None:
    operation = client.app.openapi()["paths"][URL]["post"]
    responses = operation["responses"]

    assert set(responses) == {"201", "409", "422"}
    assert responses["201"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "DataResponse_UserPublic_"
    )
    for code in ("409", "422"):
        schema = responses[code]["content"]["application/json"]["schema"]
        assert schema == {"$ref": "#/components/schemas/ErrorResponse"}


def test_openapi_public_user_schema_has_no_credentials(client: TestClient) -> None:
    schemas = client.app.openapi()["components"]["schemas"]

    assert set(schemas["UserPublic"]["properties"]) == {
        "id",
        "name",
        "email",
        "created_at",
    }


def test_health_endpoint_is_unchanged(client: TestClient) -> None:
    response = client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
