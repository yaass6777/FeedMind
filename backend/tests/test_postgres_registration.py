"""``POST /api/v1/auth/register`` against real PostgreSQL (opt-in).

Runs against feedmind_test only (see conftest.py safeguards). The service's
``commit()`` and ``rollback()`` act on a SAVEPOINT because the Session joins the
fixture's outer transaction, which is always rolled back, so no rows are left
behind. Row counts and stored values are read back through the same connection.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from conftest import SECRET, api_client, app_settings
from fastapi.testclient import TestClient
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session

from app.core import config
from app.core.config import Settings
from app.core.security import verify_password
from app.repositories import user as user_repository

pytestmark = pytest.mark.integration

URL = "/api/v1/auth/register"
VALID = {
    "name": "Ada Lovelace",
    "email": "ada@example.com",
    "password": "correct-horse",
}
LEAK_MARKERS = (
    "uq_users_email",
    "duplicate key",
    "violates",
    "INSERT INTO",
    "IntegrityError",
    "psycopg",
    "Traceback",
)


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in ("APP_NAME", "APP_ENV", "DEBUG", "SECRET_KEY", "DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    config.get_settings.cache_clear()
    yield
    config.get_settings.cache_clear()


@pytest.fixture
def client(session: Session) -> TestClient:
    return api_client(session, app_settings(SECRET))


def register(client: TestClient, **overrides: Any):
    return client.post(URL, json={**VALID, **overrides})


def user_count(test_db: Connection) -> int:
    return test_db.execute(text("SELECT count(*) FROM users")).scalar_one()


def stored_user(test_db: Connection, email: str) -> dict[str, Any]:
    row = test_db.execute(
        text("SELECT * FROM users WHERE email = :email"), {"email": email}
    ).mappings()
    return dict(row.one())


def test_registration_persists_a_normalized_user(
    client: TestClient, test_db: Connection
) -> None:
    before = user_count(test_db)

    response = register(client, email="  Ada@Example.COM ", name="  Ada  ")

    assert response.status_code == 201
    data = response.json()["data"]
    assert set(data) == {"id", "name", "email", "created_at"}
    assert data["email"] == "ada@example.com"
    assert data["name"] == "Ada"
    assert user_count(test_db) == before + 1
    row = stored_user(test_db, "ada@example.com")
    assert row["id"] == data["id"]
    assert row["is_active"] is True


def test_password_is_stored_as_an_argon2_hash(
    client: TestClient, test_db: Connection
) -> None:
    response = register(client)

    row = stored_user(test_db, "ada@example.com")
    assert row["password_hash"].startswith("$argon2")
    assert VALID["password"] not in row["password_hash"]
    assert verify_password(VALID["password"], row["password_hash"])
    assert VALID["password"] not in response.text
    assert "$argon2" not in response.text


def test_created_at_in_response_is_utc(client: TestClient) -> None:
    created_at = register(client).json()["data"]["created_at"]

    assert created_at.endswith(("Z", "+00:00"))


def test_values_at_the_database_limits_are_stored(
    client: TestClient, test_db: Connection
) -> None:
    longest_email = "a" * 64 + "@" + ".".join(["b" * 63, "c" * 63, "d" * 57]) + ".com"

    response = register(client, name="n" * 100, email=longest_email)

    assert response.status_code == 201
    row = stored_user(test_db, longest_email)
    assert len(row["name"]) == 100
    assert len(row["email"]) == 254


@pytest.mark.parametrize(
    "email",
    ["ada@example.com", "ADA@EXAMPLE.COM", "Ada@Example.com", "  ada@example.com "],
)
def test_duplicate_email_returns_409(
    client: TestClient, test_db: Connection, email: str
) -> None:
    assert register(client).status_code == 201
    before = user_count(test_db)

    response = register(client, email=email, name="Impostor")

    assert response.status_code == 409
    assert response.json() == {
        "error": {
            "code": "EMAIL_ALREADY_REGISTERED",
            "message": "An account with this email already exists.",
        }
    }
    assert user_count(test_db) == before
    assert stored_user(test_db, "ada@example.com")["name"] == "Ada Lovelace"


def test_unique_constraint_is_the_final_guard_against_a_lost_race(
    client: TestClient,
    test_db: Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Blind the up-front check, as if a concurrent request had not committed yet.

    The INSERT then hits the real ``uq_users_email`` constraint in PostgreSQL.
    """
    assert register(client).status_code == 201
    before = user_count(test_db)
    monkeypatch.setattr(user_repository, "get_by_email", lambda db, email: None)

    response = register(client, name="Racer")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "EMAIL_ALREADY_REGISTERED"
    for marker in LEAK_MARKERS:
        assert marker not in response.text
    assert user_count(test_db) == before
    # The failed attempt was rolled back: the same session is still usable.
    monkeypatch.undo()
    assert register(client, email="other@example.com").status_code == 201


def test_registration_needs_no_authentication(client: TestClient) -> None:
    response = client.post(URL, json=VALID)  # no Authorization header

    assert response.status_code == 201


def test_invalid_requests_leave_the_database_untouched(
    client: TestClient, test_db: Connection
) -> None:
    before = user_count(test_db)

    for payload in (
        {**VALID, "email": "not-an-email"},
        {**VALID, "name": ""},
        {**VALID, "password": "short"},
        {"name": "Ada"},
    ):
        assert client.post(URL, json=payload).status_code == 422

    assert user_count(test_db) == before
