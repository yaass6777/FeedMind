"""``GET /api/v1/users/me`` against real PostgreSQL (opt-in, feedmind_test only).

The account is created and authenticated through the real registration and login
endpoints. The Session joins the always-rolled-back fixture transaction.
"""

from typing import Any

import pytest
from conftest import api_client, app_settings, bearer
from fastapi.testclient import TestClient
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("isolated_env")]

URL = "/api/v1/users/me"
PASSWORD = "correct-horse"


@pytest.fixture
def client(session: Session) -> TestClient:
    return api_client(session, app_settings())


@pytest.fixture
def registered(client: TestClient) -> dict[str, Any]:
    response = client.post(
        "/api/v1/auth/register",
        json={"name": "Ada Lovelace", "email": "Ada@Example.com", "password": PASSWORD},
    )
    assert response.status_code == 201
    return response.json()["data"]


@pytest.fixture
def token(client: TestClient, registered: dict[str, Any]) -> str:
    response = client.post(
        "/api/v1/auth/login", json={"email": "ada@example.com", "password": PASSWORD}
    )
    return response.json()["data"]["access_token"]


def test_login_token_returns_the_registered_profile(
    client: TestClient, registered: dict[str, Any], token: str
) -> None:
    response = client.get(URL, headers=bearer(token))

    assert response.status_code == 200
    assert response.json() == {"data": registered}
    assert response.json()["data"]["created_at"].endswith(("Z", "+00:00"))
    for forbidden in ("password", "$argon2", "is_active"):
        assert forbidden not in response.text


def test_missing_or_invalid_token_is_unauthorized(
    client: TestClient, registered: dict[str, Any]
) -> None:
    for headers in ({}, bearer("garbage"), {"Authorization": "Basic abc"}):
        response = client.get(URL, headers=headers)

        assert response.status_code == 401
        assert response.json()["error"]["code"] == "UNAUTHORIZED"
        assert response.headers["www-authenticate"] == "Bearer"


def test_deactivated_user_is_rejected_with_a_still_valid_token(
    client: TestClient,
    test_db: Connection,
    session: Session,
    registered: dict[str, Any],
    token: str,
) -> None:
    assert client.get(URL, headers=bearer(token)).status_code == 200

    test_db.execute(
        text("UPDATE users SET is_active = false WHERE id = :id"),
        {"id": registered["id"]},
    )
    session.expire_all()

    response = client.get(URL, headers=bearer(token))
    assert response.status_code == 401
    assert "ada@example.com" not in response.text


def test_endpoint_does_not_modify_the_user_row(
    client: TestClient, test_db: Connection, registered: dict[str, Any], token: str
) -> None:
    query = text("SELECT users.*, xmin::text AS row_version FROM users WHERE id = :id")
    before = dict(test_db.execute(query, {"id": registered["id"]}).mappings().one())

    assert client.get(URL, headers=bearer(token)).status_code == 200

    assert (
        dict(test_db.execute(query, {"id": registered["id"]}).mappings().one())
        == before
    )
