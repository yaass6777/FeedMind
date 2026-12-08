"""Unit tests for ``POST /api/v1/auth/login`` (no database needed).

``get_db`` is overridden with an in-memory fake session that records every write
operation, so the tests can prove login is read-only. Real-PostgreSQL behaviour is
covered in test_postgres_login.py.
"""

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any

import pytest
from conftest import APP_SECRET, CORS, DB_URL
from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy import Select

from app import main
from app.core import config, security
from app.core.config import Settings
from app.core.dependencies import get_current_user
from app.core.security import (
    InvalidTokenError,
    decode_access_token,
    hash_password,
    verify_password,
)
from app.db.session import get_db
from app.models import User
from app.services import auth as auth_service

ENV_SECRET = "e" * 40  # what get_settings() would use; the app uses APP_SECRET
URL = "/api/v1/auth/login"
PASSWORD = "correct-horse"
PASSWORD_HASH = hash_password(PASSWORD)
DB_TIME = datetime(2026, 3, 1, 12, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))
INVALID_BODY = {
    "error": {"code": "INVALID_CREDENTIALS", "message": "Invalid email or password."}
}


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[pytest.MonkeyPatch]:
    """get_settings() gets a *different* key than the application, on purpose."""
    for name in ("APP_NAME", "APP_ENV", "DEBUG", "ACCESS_TOKEN_EXPIRE_MINUTES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SECRET_KEY", ENV_SECRET)
    monkeypatch.setenv("DATABASE_URL", DB_URL)
    monkeypatch.setenv("CORS_ORIGINS", CORS)
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    config.get_settings.cache_clear()
    main._default_app.cache_clear()
    auth_service._dummy_password_hash.cache_clear()
    yield monkeypatch
    config.get_settings.cache_clear()
    main._default_app.cache_clear()
    auth_service._dummy_password_hash.cache_clear()


def app_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "secret_key": APP_SECRET,
        "database_url": DB_URL,
        "cors_origins": CORS,
        "access_token_expire_minutes": 5,
    }
    values.update(overrides)
    return Settings(**values)


def make_user(user_id: int, email: str, *, is_active: bool = True) -> User:
    return User(
        id=user_id,
        name=f"User {user_id}",
        email=email,
        password_hash=PASSWORD_HASH,
        is_active=is_active,
        created_at=DB_TIME,
        updated_at=DB_TIME,
    )


class FakeSession:
    """Answers lookups by email or id and counts every write-type call."""

    def __init__(self, *users: User) -> None:
        self.users = list(users)
        self.scalar_calls = 0
        self.writes: list[str] = []

    def scalar(self, statement: Select[Any]) -> User | None:
        self.scalar_calls += 1
        (value,) = statement.compile().params.values()
        key = "email" if isinstance(value, str) else "id"
        return next((u for u in self.users if getattr(u, key) == value), None)

    def add(self, *args: Any) -> None:
        self.writes.append("add")

    def flush(self) -> None:
        self.writes.append("flush")

    def commit(self) -> None:
        self.writes.append("commit")

    def rollback(self) -> None:
        self.writes.append("rollback")

    def delete(self, *args: Any) -> None:
        self.writes.append("delete")

    def refresh(self, *args: Any) -> None:
        self.writes.append("refresh")

    def merge(self, *args: Any) -> None:
        self.writes.append("merge")


@pytest.fixture
def active_user() -> User:
    return make_user(7, "ada@example.com")


@pytest.fixture
def inactive_user() -> User:
    return make_user(8, "gone@example.com", is_active=False)


@pytest.fixture
def session(active_user: User, inactive_user: User) -> FakeSession:
    return FakeSession(active_user, inactive_user)


def build_client(session: FakeSession, settings: Settings | None = None) -> TestClient:
    app = main.create_app(settings or app_settings())

    @app.get("/test/me")
    def me(user: Annotated[User, Depends(get_current_user)]) -> dict[str, int]:
        return {"id": user.id}

    app.dependency_overrides[get_db] = lambda: session
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def client(session: FakeSession) -> TestClient:
    return build_client(session)


def login(client: TestClient, **overrides: Any):
    payload = {"email": "ada@example.com", "password": PASSWORD, **overrides}
    return client.post(URL, json=payload)


def assert_invalid_credentials(response: Any) -> None:
    assert response.status_code == 401
    assert response.json() == INVALID_BODY
    assert response.headers["www-authenticate"] == "Bearer"


def assert_validation_error(response: Any) -> None:
    assert response.status_code == 422
    body = response.json()
    assert list(body) == ["error"]
    assert body["error"]["code"] == "VALIDATION_ERROR"


# --- Successful login ------------------------------------------------------------------


def test_correct_credentials_return_200_with_data_envelope(client: TestClient) -> None:
    response = login(client)

    assert response.status_code == 200
    body = response.json()
    assert list(body) == ["data"]
    assert set(body["data"]) == {"access_token", "token_type", "expires_in", "user"}


def test_token_type_is_bearer(client: TestClient) -> None:
    assert login(client).json()["data"]["token_type"] == "Bearer"


def test_returned_public_user_fields_are_correct(client: TestClient) -> None:
    user = login(client).json()["data"]["user"]

    assert set(user) == {"id", "name", "email", "created_at"}
    assert user["id"] == 7
    assert user["name"] == "User 7"
    assert user["email"] == "ada@example.com"
    parsed = datetime.fromisoformat(user["created_at"])
    assert parsed.utcoffset() == timedelta(0)
    assert parsed == DB_TIME


def test_token_decodes_with_the_applications_settings(client: TestClient) -> None:
    token = login(client).json()["data"]["access_token"]

    payload = decode_access_token(token, settings=app_settings())

    assert payload.subject == "7"
    assert payload.expires_at - payload.issued_at == timedelta(minutes=5)


def test_token_is_signed_with_the_app_key_not_the_global_one(
    client: TestClient,
) -> None:
    """Login uses app.state.settings; get_settings() holds a different key."""
    token = login(client).json()["data"]["access_token"]

    with pytest.raises(InvalidTokenError):
        decode_access_token(token)  # falls back to get_settings() / ENV_SECRET


def test_expires_in_matches_configured_minutes_in_seconds(client: TestClient) -> None:
    assert login(client).json()["data"]["expires_in"] == 5 * 60


@pytest.mark.parametrize("minutes", [1, 30, 120, 10_080])
def test_expires_in_follows_the_setting_and_the_token(
    session: FakeSession, minutes: int
) -> None:
    settings = app_settings(access_token_expire_minutes=minutes)
    client = build_client(session, settings)

    data = login(client).json()["data"]

    assert data["expires_in"] == minutes * 60
    payload = decode_access_token(data["access_token"], settings=settings)
    assert (payload.expires_at - payload.issued_at).total_seconds() == data[
        "expires_in"
    ]


def test_default_expiry_is_thirty_minutes(session: FakeSession) -> None:
    settings = Settings(secret_key=APP_SECRET, database_url=DB_URL, cors_origins=CORS)
    client = build_client(session, settings)

    assert login(client).json()["data"]["expires_in"] == 1800


def test_email_is_normalized_for_login(client: TestClient) -> None:
    response = login(client, email="  ADA@Example.COM  ")

    assert response.status_code == 200
    assert response.json()["data"]["user"]["id"] == 7


def test_password_whitespace_is_significant(session: FakeSession) -> None:
    session.users.append(
        User(
            id=9,
            name="Spacey",
            email="spacey@example.com",
            password_hash=hash_password("  padded  "),
            is_active=True,
            created_at=DB_TIME,
        )
    )
    client = build_client(session)

    ok = login(client, email="spacey@example.com", password="  padded  ")
    trimmed = login(client, email="spacey@example.com", password="padded")

    assert ok.status_code == 200
    assert_invalid_credentials(trimmed)


def test_issued_token_authenticates_protected_requests(client: TestClient) -> None:
    token = login(client).json()["data"]["access_token"]

    response = client.get("/test/me", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert response.json() == {"id": 7}


def test_response_never_contains_credentials_or_internal_fields(
    client: TestClient,
) -> None:
    text = login(client).text

    for forbidden in (PASSWORD, "$argon2", "password_hash", "is_active", "updated_at"):
        assert forbidden not in text


def test_password_of_maximum_length_is_processed(client: TestClient) -> None:
    assert_invalid_credentials(login(client, password="p" * 128))


# --- Invalid credentials ---------------------------------------------------------------------

BAD_LOGINS = {
    "unknown email": {"email": "nobody@example.com"},
    "wrong password": {"password": "wrong-password"},
    "inactive account": {"email": "gone@example.com"},
    "inactive account, wrong password": {
        "email": "gone@example.com",
        "password": "wrong-password",
    },
}


@pytest.mark.parametrize("overrides", BAD_LOGINS.values(), ids=BAD_LOGINS.keys())
def test_bad_login_returns_the_generic_401(
    client: TestClient, overrides: dict[str, str]
) -> None:
    assert_invalid_credentials(login(client, **overrides))


def test_all_failures_are_externally_identical(client: TestClient) -> None:
    responses = [login(client, **overrides) for overrides in BAD_LOGINS.values()]

    fingerprints = {
        (
            r.status_code,
            r.text,
            r.headers["www-authenticate"],
            r.headers["content-type"],
            r.headers["content-length"],
        )
        for r in responses
    }
    assert len(fingerprints) == 1


def test_failure_responses_leak_nothing_about_the_account(client: TestClient) -> None:
    for overrides in BAD_LOGINS.values():
        text = login(client, **overrides).text.lower()

        for forbidden in (
            "ada@example.com",
            "gone@example.com",
            "nobody@example.com",
            "wrong-password",
            PASSWORD,
            "inactive",
            "disabled",
            "not found",
            "no account",
            "does not exist",
            "$argon2",
            "password_hash",
            "user 7",
        ):
            assert forbidden not in text


def test_inactive_user_with_correct_password_cannot_log_in(
    client: TestClient, inactive_user: User
) -> None:
    assert verify_password(PASSWORD, inactive_user.password_hash)

    assert_invalid_credentials(login(client, email="gone@example.com"))


def test_failed_login_issues_no_token(client: TestClient) -> None:
    for overrides in BAD_LOGINS.values():
        assert "access_token" not in login(client, **overrides).text


# --- Timing equalisation ------------------------------------------------------------------------


@pytest.fixture
def verify_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []
    real = verify_password

    def spy(password: str, password_hash: str) -> bool:
        calls.append((password, password_hash))
        return real(password, password_hash)

    monkeypatch.setattr(auth_service, "verify_password", spy)
    return calls


@pytest.mark.parametrize("overrides", BAD_LOGINS.values(), ids=BAD_LOGINS.keys())
def test_a_password_verification_runs_in_every_failure_case(
    client: TestClient,
    verify_calls: list[tuple[str, str]],
    overrides: dict[str, str],
) -> None:
    login(client, **overrides)

    assert len(verify_calls) == 1


def test_unknown_email_is_verified_against_a_dummy_argon2_hash(
    client: TestClient, verify_calls: list[tuple[str, str]]
) -> None:
    login(client, email="nobody@example.com")

    ((_, used_hash),) = verify_calls
    assert used_hash.startswith("$argon2")
    assert used_hash != PASSWORD_HASH


def test_dummy_hash_is_created_once(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    created: list[str] = []
    real = hash_password

    def counting(password: str) -> str:
        created.append(password)
        return real(password)

    monkeypatch.setattr(auth_service, "hash_password", counting)

    login(client, email="nobody@example.com")
    login(client, email="other@example.com")

    assert len(created) == 1


def test_real_hash_is_used_for_known_users(
    client: TestClient, verify_calls: list[tuple[str, str]]
) -> None:
    login(client)

    assert verify_calls == [(PASSWORD, PASSWORD_HASH)]


# --- Validation -------------------------------------------------------------------------------------


@pytest.mark.parametrize("field", ["email", "password"])
def test_missing_field_is_rejected(client: TestClient, field: str) -> None:
    payload = {"email": "ada@example.com", "password": PASSWORD}
    del payload[field]

    assert_validation_error(client.post(URL, json=payload))


@pytest.mark.parametrize(
    "email",
    ["", "   ", "plainaddress", "@example.com", "ada@", "Ada <ada@example.com>"]
    + [None, 123, True, ["ada@example.com"], {"a": 1}],
)
def test_invalid_email_is_rejected(client: TestClient, email: object) -> None:
    assert_validation_error(login(client, email=email))


@pytest.mark.parametrize(
    "password", ["", None, 12345678, True, ["x"], {"a": 1}, "p" * 129]
)
def test_invalid_password_is_rejected(client: TestClient, password: object) -> None:
    assert_validation_error(login(client, password=password))


def test_malformed_json_is_rejected(client: TestClient) -> None:
    response = client.post(
        URL, content="{not json", headers={"Content-Type": "application/json"}
    )

    assert_validation_error(response)


@pytest.mark.parametrize("body", ["[]", '"text"', "null", "123", "true"])
def test_non_object_json_is_rejected(client: TestClient, body: str) -> None:
    response = client.post(
        URL, content=body, headers={"Content-Type": "application/json"}
    )

    assert_validation_error(response)


def test_empty_body_is_rejected(client: TestClient) -> None:
    assert_validation_error(client.post(URL))


def test_invalid_requests_never_query_the_database(
    client: TestClient, session: FakeSession
) -> None:
    login(client, email="nope")
    login(client, password="")
    client.post(URL, json={})

    assert session.scalar_calls == 0


def test_validation_error_does_not_echo_credentials(client: TestClient) -> None:
    response = login(client, email="not-an-email", password="p" * 129)

    assert response.status_code == 422
    assert "not-an-email" not in response.text
    assert "p" * 129 not in response.text


def test_login_does_not_enforce_the_registration_password_minimum(
    session: FakeSession,
) -> None:
    session.users.append(
        User(
            id=10,
            name="Short",
            email="short@example.com",
            password_hash=hash_password("abc"),
            is_active=True,
            created_at=DB_TIME,
        )
    )
    client = build_client(session)

    assert login(client, email="short@example.com", password="abc").status_code == 200


# --- Extra fields cannot change behaviour ---------------------------------------------------------


@pytest.mark.parametrize(
    "extra",
    [
        {"is_active": True},
        {"id": 7},
        {"user_id": 7},
        {"password_hash": PASSWORD_HASH},
        {"role": "admin", "is_admin": True},
        {"token_type": "None", "expires_in": 10**9},
    ],
)
def test_extra_fields_cannot_bypass_authentication(
    client: TestClient, extra: dict[str, Any]
) -> None:
    assert_invalid_credentials(login(client, password="wrong-password", **extra))
    assert_invalid_credentials(login(client, email="gone@example.com", **extra))
    assert_invalid_credentials(login(client, email="nobody@example.com", **extra))


def test_extra_fields_cannot_alter_a_successful_login(
    client: TestClient, session: FakeSession, active_user: User
) -> None:
    before = (active_user.is_active, active_user.password_hash, active_user.name)

    response = login(client, is_active=False, name="Hacker", expires_in=10**9)

    assert response.status_code == 200
    assert response.json()["data"]["expires_in"] == 300
    assert response.json()["data"]["user"]["name"] == "User 7"
    assert (
        active_user.is_active,
        active_user.password_hash,
        active_user.name,
    ) == before
    assert session.writes == []


# --- Architecture and transaction behaviour ----------------------------------------------------------


def test_login_needs_no_authentication(client: TestClient) -> None:
    response = client.post(URL, json={"email": "ada@example.com", "password": PASSWORD})

    assert response.status_code == 200  # no Authorization header was sent
    assert "security" not in client.app.openapi()["paths"][URL]["post"]


@pytest.mark.parametrize("overrides", [{}, *BAD_LOGINS.values()])
def test_login_never_writes_commits_or_rolls_back(
    client: TestClient, session: FakeSession, overrides: dict[str, str]
) -> None:
    login(client, **overrides)

    assert session.writes == []
    assert session.scalar_calls == 1


def test_login_does_not_modify_the_user_record(
    client: TestClient, session: FakeSession, active_user: User
) -> None:
    columns = ("id", "name", "email", "password_hash", "is_active", "updated_at")
    before = {name: getattr(active_user, name) for name in columns}

    for _ in range(3):
        login(client)

    assert {name: getattr(active_user, name) for name in columns} == before
    assert session.writes == []


def test_service_is_read_only_on_success_and_failure(session: FakeSession) -> None:
    settings = app_settings()

    result = auth_service.authenticate_user(
        session, email="ADA@example.com", password=PASSWORD, settings=settings
    )
    with pytest.raises(auth_service.InvalidCredentialsError):
        auth_service.authenticate_user(
            session, email="ada@example.com", password="nope", settings=settings
        )

    assert result.user.id == 7
    assert session.writes == []


def test_service_returns_token_and_expiry_from_one_lifetime(
    session: FakeSession,
) -> None:
    settings = app_settings(access_token_expire_minutes=42)

    result = auth_service.authenticate_user(
        session, email="ada@example.com", password=PASSWORD, settings=settings
    )

    payload = decode_access_token(result.access_token, settings=settings)
    assert result.expires_in == 42 * 60
    assert (payload.expires_at - payload.issued_at).total_seconds() == result.expires_in


def test_global_settings_are_never_consulted(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden() -> Settings:
        raise AssertionError("get_settings() must not be called during login")

    # A context, so the patches are undone before the autouse fixture's teardown
    # calls config.get_settings.cache_clear().
    with monkeypatch.context() as patched:
        patched.setattr(config, "get_settings", forbidden)
        patched.setattr(security, "get_settings", forbidden)

        assert login(client).status_code == 200


def test_unexpected_database_failure_is_a_generic_500(
    client: TestClient, session: FakeSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(statement: Any) -> None:
        raise RuntimeError("connection to db:5432 refused")

    monkeypatch.setattr(session, "scalar", broken)

    response = login(client)

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "INTERNAL_SERVER_ERROR"
    assert "db:5432" not in response.text
    assert session.writes == []


# --- OpenAPI and unchanged endpoints -------------------------------------------------------------------


def test_openapi_documents_login_responses(client: TestClient) -> None:
    responses = client.app.openapi()["paths"][URL]["post"]["responses"]

    assert set(responses) == {"200", "401", "422"}
    success = responses["200"]["content"]["application/json"]["schema"]["$ref"]
    assert success.endswith("DataResponse_LoginResponse_")
    for code in ("401", "422"):
        schema = responses[code]["content"]["application/json"]["schema"]
        assert schema == {"$ref": "#/components/schemas/ErrorResponse"}


def test_openapi_login_response_schema_has_no_credentials(client: TestClient) -> None:
    schemas = client.app.openapi()["components"]["schemas"]

    assert set(schemas["LoginResponse"]["properties"]) == {
        "access_token",
        "token_type",
        "expires_in",
        "user",
    }
    assert set(schemas["UserPublic"]["properties"]) == {
        "id",
        "name",
        "email",
        "created_at",
    }


def test_registration_and_health_are_unchanged(client: TestClient) -> None:
    assert client.get("/api/v1/health").json() == {"status": "ok"}
    paths = client.app.openapi()["paths"]
    assert "/api/v1/auth/register" in paths
    # Under /users: GET and PATCH /me (no account deletion), the source
    # subscriptions added in Stage 2C, the category preferences of M3-A and the
    # interaction listings of M3-B.
    assert {p for p in paths if p.startswith("/api/v1/users")} == {
        "/api/v1/users/me",
        "/api/v1/users/me/sources",
        "/api/v1/users/me/sources/{source_id}",
        "/api/v1/users/me/preferences",
        "/api/v1/users/me/bookmarks",
        "/api/v1/users/me/history",
        "/api/v1/users/me/feedback",
    }
    assert set(paths["/api/v1/users/me"]) == {"get", "patch"}
