"""``PATCH /api/v1/users/me`` against real PostgreSQL (opt-in, feedmind_test only).

Accounts are created and authenticated through the real registration and login
endpoints. The Session joins the always-rolled-back fixture transaction, so the
service's commit()/rollback() act on SAVEPOINTs and nothing is left behind.

PostgreSQL's ``now()`` is constant within a transaction, so ``updated_at`` is first
moved into the past with raw SQL; a real update must then move it forward and a
no-op must leave it alone.
"""

from typing import Any

import pytest
from conftest import api_client, app_settings
from fastapi.testclient import TestClient
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session

from app.repositories import user as user_repository

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("isolated_env")]

URL = "/api/v1/users/me"
PASSWORD = "correct-horse"
LEAK_MARKERS = (
    "uq_users_email",
    "duplicate key",
    "violates",
    "UPDATE users",
    "psycopg",
)


@pytest.fixture
def client(session: Session) -> TestClient:
    return api_client(session, app_settings())


def register(client: TestClient, email: str, name: str = "Some User") -> dict[str, Any]:
    response = client.post(
        "/api/v1/auth/register",
        json={"name": name, "email": email, "password": PASSWORD},
    )
    assert response.status_code == 201
    return response.json()["data"]


def token_for(client: TestClient, email: str) -> dict[str, str]:
    response = client.post(
        "/api/v1/auth/login", json={"email": email, "password": PASSWORD}
    )
    return {"Authorization": f"Bearer {response.json()['data']['access_token']}"}


@pytest.fixture
def ada(client: TestClient) -> dict[str, Any]:
    return register(client, "ada@example.com", "Ada Lovelace")


@pytest.fixture
def grace(client: TestClient) -> dict[str, Any]:
    return register(client, "grace@example.com", "Grace Hopper")


@pytest.fixture
def auth(client: TestClient, ada: dict[str, Any]) -> dict[str, str]:
    return token_for(client, "ada@example.com")


def row(test_db: Connection, user_id: int) -> dict[str, Any]:
    result = test_db.execute(
        text("SELECT users.*, xmin::text AS row_version FROM users WHERE id = :id"),
        {"id": user_id},
    ).mappings()
    return dict(result.one())


def age_updated_at(test_db: Connection, session: Session, user_id: int) -> Any:
    test_db.execute(
        text("UPDATE users SET updated_at = now() - interval '1 day' WHERE id = :id"),
        {"id": user_id},
    )
    session.expire_all()
    return row(test_db, user_id)["updated_at"]


def test_update_name_persists(
    client: TestClient, test_db: Connection, ada: dict[str, Any], auth: dict[str, str]
) -> None:
    response = client.patch(URL, json={"name": "  Ada King  "}, headers=auth)

    assert response.status_code == 200
    assert response.json()["data"] == {**ada, "name": "Ada King"}
    stored = row(test_db, ada["id"])
    assert stored["name"] == "Ada King"
    assert stored["email"] == "ada@example.com"


def test_update_email_and_both_fields_persist_normalized(
    client: TestClient, test_db: Connection, ada: dict[str, Any], auth: dict[str, str]
) -> None:
    response = client.patch(
        URL, json={"name": "Ada King", "email": "  Ada.King@Example.COM "}, headers=auth
    )

    assert response.status_code == 200
    stored = row(test_db, ada["id"])
    assert (stored["name"], stored["email"]) == ("Ada King", "ada.king@example.com")
    assert response.json()["data"]["email"] == "ada.king@example.com"


def test_updated_email_works_for_subsequent_login(
    client: TestClient, ada: dict[str, Any], auth: dict[str, str]
) -> None:
    client.patch(URL, json={"email": "new@example.com"}, headers=auth)

    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": "new@example.com", "password": PASSWORD},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": "ada@example.com", "password": PASSWORD},
        ).status_code
        == 401
    )


def test_hash_state_and_created_at_are_untouched_and_updated_at_advances(
    client: TestClient,
    test_db: Connection,
    session: Session,
    ada: dict[str, Any],
    auth: dict[str, str],
) -> None:
    old_updated_at = age_updated_at(test_db, session, ada["id"])
    before = row(test_db, ada["id"])

    assert client.patch(URL, json={"name": "Ada King"}, headers=auth).status_code == 200

    after = row(test_db, ada["id"])
    for column in ("password_hash", "is_active", "created_at", "id"):
        assert after[column] == before[column]
    assert after["updated_at"] > old_updated_at


def test_noop_causes_no_update_at_all(
    client: TestClient,
    test_db: Connection,
    session: Session,
    ada: dict[str, Any],
    auth: dict[str, str],
) -> None:
    age_updated_at(test_db, session, ada["id"])
    before = row(test_db, ada["id"])

    response = client.patch(
        URL, json={"name": "Ada Lovelace", "email": "ADA@Example.com"}, headers=auth
    )

    assert response.status_code == 200
    assert row(test_db, ada["id"]) == before  # incl. updated_at and xmin


def test_duplicate_email_returns_409_and_changes_nothing(
    client: TestClient,
    test_db: Connection,
    ada: dict[str, Any],
    grace: dict[str, Any],
    auth: dict[str, str],
) -> None:
    before_ada, before_grace = row(test_db, ada["id"]), row(test_db, grace["id"])

    response = client.patch(
        URL, json={"name": "Renamed", "email": " GRACE@example.com "}, headers=auth
    )

    assert response.status_code == 409
    assert response.json() == {
        "error": {
            "code": "EMAIL_ALREADY_REGISTERED",
            "message": "An account with this email already exists.",
        }
    }
    assert row(test_db, ada["id"]) == before_ada
    assert row(test_db, grace["id"]) == before_grace


def test_unique_constraint_is_the_final_guard_against_a_lost_race(
    client: TestClient,
    test_db: Connection,
    ada: dict[str, Any],
    grace: dict[str, Any],
    auth: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Blind the up-front check; the real ``uq_users_email`` constraint must fire."""
    monkeypatch.setattr(user_repository, "get_by_email", lambda db, email: None)

    response = client.patch(
        URL, json={"name": "Racer", "email": "grace@example.com"}, headers=auth
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "EMAIL_ALREADY_REGISTERED"
    for marker in LEAK_MARKERS:
        assert marker not in response.text
    # Rolled back: the stored rows are unchanged and the session is still usable.
    assert row(test_db, ada["id"])["email"] == "ada@example.com"
    assert row(test_db, ada["id"])["name"] == "Ada Lovelace"
    monkeypatch.undo()
    again = client.patch(URL, json={"email": "free@example.com"}, headers=auth)
    assert again.status_code == 200
    assert client.get(URL, headers=auth).json()["data"]["email"] == "free@example.com"


def test_only_the_authenticated_user_is_changed(
    client: TestClient,
    test_db: Connection,
    ada: dict[str, Any],
    grace: dict[str, Any],
    auth: dict[str, str],
) -> None:
    before = row(test_db, grace["id"])

    client.patch(
        f"{URL}?user_id={grace['id']}", json={"name": "Ada King"}, headers=auth
    )

    assert row(test_db, grace["id"]) == before
    assert row(test_db, ada["id"])["name"] == "Ada King"


def test_unknown_fields_cannot_change_account_state(
    client: TestClient, test_db: Connection, ada: dict[str, Any], auth: dict[str, str]
) -> None:
    before = row(test_db, ada["id"])

    for body in (
        {"is_active": False},
        {"password_hash": "x"},
        {"name": "Ada King", "password": "new-password-123"},
    ):
        assert client.patch(URL, json=body, headers=auth).status_code == 422

    assert row(test_db, ada["id"]) == before


def test_authentication_is_required_and_inactive_users_are_rejected(
    client: TestClient,
    test_db: Connection,
    session: Session,
    ada: dict[str, Any],
    auth: dict[str, str],
) -> None:
    assert client.patch(URL, json={"name": "X"}).status_code == 401
    assert (
        client.patch(
            URL, json={"name": "X"}, headers={"Authorization": "Bearer x"}
        ).status_code
        == 401
    )

    test_db.execute(
        text("UPDATE users SET is_active = false WHERE id = :id"), {"id": ada["id"]}
    )
    session.expire_all()
    response = client.patch(URL, json={"name": "Hacked"}, headers=auth)

    assert response.status_code == 401
    assert row(test_db, ada["id"])["name"] == "Ada Lovelace"
