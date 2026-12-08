"""``get_current_user`` against real PostgreSQL (opt-in).

Runs against feedmind_test only (see conftest.py safeguards). Users are created
through a Session that is joined to the fixture's always-rolled-back transaction
(each flush inside a SAVEPOINT), so no rows are left behind.
"""

from itertools import count
from typing import Annotated, Any

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core import config
from app.core.dependencies import get_current_user
from app.core.security import create_access_token
from app.db.session import get_db
from app.models import User

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("isolated_env")]

_sequence = count(1)


@pytest.fixture
def client(session: Session) -> TestClient:
    app = FastAPI()
    # create_app() does this; get_current_user reads the settings from here.
    app.state.settings = config.get_settings()

    @app.get("/protected")
    def protected(user: Annotated[User, Depends(get_current_user)]) -> dict[str, Any]:
        return {"id": user.id, "email": user.email}

    app.dependency_overrides[get_db] = lambda: session
    return TestClient(app)


def create_user(session: Session, *, is_active: bool = True) -> User:
    token = next(_sequence)
    user = User(
        name=f"Auth Test {token}",
        email=f"auth-test-{token}@example.com",
        password_hash="not-a-real-hash",
        is_active=is_active,
    )
    session.add(user)
    session.flush()  # assigns the BIGINT identity id
    return user


def bearer(user_id: int) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user_id)}"}


def test_active_user_is_returned(client: TestClient, session: Session) -> None:
    user = create_user(session)

    response = client.get("/protected", headers=bearer(user.id))

    assert response.status_code == 200
    assert response.json() == {"id": user.id, "email": user.email}


def test_inactive_user_is_unauthorized(client: TestClient, session: Session) -> None:
    user = create_user(session, is_active=False)

    response = client.get("/protected", headers=bearer(user.id))

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_deactivation_takes_effect_for_existing_tokens(
    client: TestClient, session: Session
) -> None:
    user = create_user(session)
    headers = bearer(user.id)
    assert client.get("/protected", headers=headers).status_code == 200

    user.is_active = False
    session.flush()

    assert client.get("/protected", headers=headers).status_code == 401


def test_nonexistent_user_is_unauthorized(client: TestClient, session: Session) -> None:
    user = create_user(session)

    response = client.get("/protected", headers=bearer(user.id + 1_000_000))

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_largest_bigint_subject_is_unauthorized_not_a_server_error(
    client: TestClient,
) -> None:
    """An id that fits BIGINT is a normal lookup miss; larger ones never reach SQL."""
    for subject in (2**63 - 1, 2**63):
        response = client.get("/protected", headers=bearer(subject))

        assert response.status_code == 401
