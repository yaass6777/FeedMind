"""``POST /api/v1/auth/login`` against real PostgreSQL (opt-in).

Runs against feedmind_test only (see conftest.py safeguards). Accounts are created
through the real registration endpoint, so login is checked against genuine
Argon2 hashes stored by PostgreSQL. The Session joins the fixture's
always-rolled-back transaction, so no rows are left behind.
"""

from datetime import timedelta
from typing import Annotated, Any

import pytest
from conftest import APP_SECRET, CORS, DB_URL
from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session

from app import main
from app.core.config import Settings
from app.core.dependencies import get_current_user
from app.core.security import decode_access_token
from app.db.session import get_db
from app.models import User

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("isolated_env")]

PASSWORD = "correct-horse"
INVALID_BODY = {
    "error": {"code": "INVALID_CREDENTIALS", "message": "Invalid email or password."}
}


@pytest.fixture
def settings() -> Settings:
    return Settings(
        secret_key=APP_SECRET,
        database_url=DB_URL,
        cors_origins=CORS,
        access_token_expire_minutes=5,
    )


@pytest.fixture
def client(session: Session, settings: Settings) -> TestClient:
    app = main.create_app(settings)

    @app.get("/test/me")
    def me(user: Annotated[User, Depends(get_current_user)]) -> dict[str, int]:
        return {"id": user.id}

    app.dependency_overrides[get_db] = lambda: session
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def registered(client: TestClient) -> dict[str, Any]:
    response = client.post(
        "/api/v1/auth/register",
        json={"name": "Ada Lovelace", "email": "Ada@Example.com", "password": PASSWORD},
    )
    assert response.status_code == 201
    return response.json()["data"]


def login(client: TestClient, **overrides: Any):
    payload = {"email": "ada@example.com", "password": PASSWORD, **overrides}
    return client.post("/api/v1/auth/login", json=payload)


def deactivate(test_db: Connection, session: Session, user_id: int) -> None:
    test_db.execute(
        text("UPDATE users SET is_active = false WHERE id = :id"), {"id": user_id}
    )
    session.expire_all()  # the session must not serve its cached copy of the row


def row_state(test_db: Connection, user_id: int) -> dict[str, Any]:
    """Every column plus PostgreSQL's row-version marker, which any UPDATE changes."""
    row = test_db.execute(
        text("SELECT users.*, xmin::text AS row_version FROM users WHERE id = :id"),
        {"id": user_id},
    ).mappings()
    return dict(row.one())


def test_registered_user_can_log_in(
    client: TestClient, registered: dict[str, Any], settings: Settings
) -> None:
    response = login(client)

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["token_type"] == "Bearer"
    assert data["expires_in"] == 300
    assert data["user"] == registered
    payload = decode_access_token(data["access_token"], settings=settings)
    assert payload.subject == str(registered["id"])
    assert payload.expires_at - payload.issued_at == timedelta(minutes=5)


@pytest.mark.parametrize(
    "email", ["ADA@EXAMPLE.COM", "Ada@Example.com", "  ada@example.com "]
)
def test_login_email_is_normalized(
    client: TestClient, registered: dict[str, Any], email: str
) -> None:
    assert login(client, email=email).status_code == 200


def test_issued_token_authenticates_a_protected_request(
    client: TestClient, registered: dict[str, Any]
) -> None:
    token = login(client).json()["data"]["access_token"]

    response = client.get("/test/me", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert response.json() == {"id": registered["id"]}


def test_all_failures_return_the_same_generic_401(
    client: TestClient,
    test_db: Connection,
    session: Session,
    registered: dict[str, Any],
) -> None:
    client.post(
        "/api/v1/auth/register",
        json={"name": "Gone", "email": "gone@example.com", "password": PASSWORD},
    )
    gone_id = test_db.execute(
        text("SELECT id FROM users WHERE email = 'gone@example.com'")
    ).scalar_one()
    deactivate(test_db, session, gone_id)

    responses = [
        login(client, email="nobody@example.com"),
        login(client, password="wrong-password"),
        login(client, email="gone@example.com"),  # right password, inactive
    ]

    for response in responses:
        assert response.status_code == 401
        assert response.json() == INVALID_BODY
        assert response.headers["www-authenticate"] == "Bearer"
        assert "$argon2" not in response.text
    assert len({(r.text, r.headers["content-length"]) for r in responses}) == 1


def test_deactivating_an_account_blocks_new_logins(
    client: TestClient,
    test_db: Connection,
    session: Session,
    registered: dict[str, Any],
) -> None:
    assert login(client).status_code == 200

    deactivate(test_db, session, registered["id"])

    assert login(client).status_code == 401


def test_login_does_not_modify_the_user_row(
    client: TestClient, test_db: Connection, registered: dict[str, Any]
) -> None:
    before = row_state(test_db, registered["id"])

    assert login(client).status_code == 200
    assert login(client, password="wrong-password").status_code == 401

    assert row_state(test_db, registered["id"]) == before


def test_login_does_not_create_rows(
    client: TestClient, test_db: Connection, registered: dict[str, Any]
) -> None:
    before = test_db.execute(text("SELECT count(*) FROM users")).scalar_one()

    login(client)
    login(client, email="nobody@example.com")

    assert test_db.execute(text("SELECT count(*) FROM users")).scalar_one() == before


def test_login_needs_no_authentication_and_validates_input(
    client: TestClient, registered: dict[str, Any]
) -> None:
    assert login(client).status_code == 200  # no Authorization header sent
    assert login(client, email="not-an-email").status_code == 422
    assert login(client, password="").status_code == 422
