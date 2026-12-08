"""Unit tests for the ``get_current_user`` authentication dependency.

No database is needed: ``get_db`` is overridden with an in-memory fake session
that answers the dependency's query from a dict, using the user id actually bound
into the SQL statement (so the id taken from the token is what gets looked up).
"""

from datetime import timedelta
from typing import Annotated, Any

import pytest
from conftest import CORS, DB_URL, SECRET, bearer
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Select

from app.core.config import Settings
from app.core.dependencies import get_current_user
from app.core.security import create_access_token
from app.db.session import get_db
from app.models import User

pytestmark = pytest.mark.usefixtures("isolated_env")

EXPECTED_DETAIL = {"detail": "Could not validate credentials"}


def make_user(user_id: int, *, is_active: bool = True) -> User:
    return User(
        id=user_id,
        name=f"User {user_id}",
        email=f"user{user_id}@example.com",
        password_hash="not-a-real-hash",
        is_active=is_active,
    )


class FakeSession:
    """Stands in for a SQLAlchemy Session; records every interaction."""

    def __init__(self, *users: User) -> None:
        self.users = {user.id: user for user in users}
        self.statements: list[Select[Any]] = []
        self.commits = 0
        self.rollbacks = 0

    def scalar(self, statement: Select[Any]) -> User | None:
        self.statements.append(statement)
        (user_id,) = statement.compile().params.values()
        return self.users.get(user_id)

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1


def app_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "secret_key": SECRET,
        "database_url": DB_URL,
        "cors_origins": CORS,
    }
    values.update(overrides)
    return Settings(**values)


def build_app(session: FakeSession, settings: Settings | None = None) -> FastAPI:
    app = FastAPI()
    # create_app() does this; get_current_user reads the settings from here.
    app.state.settings = settings or app_settings()

    @app.get("/protected")
    def protected(user: Annotated[User, Depends(get_current_user)]) -> dict[str, Any]:
        return {"id": user.id, "email": user.email}

    app.dependency_overrides[get_db] = lambda: session
    return app


@pytest.fixture
def session() -> FakeSession:
    return FakeSession(
        make_user(1),
        make_user(2),
        make_user(3, is_active=False),
        make_user(2**63 - 1),
    )


@pytest.fixture
def client(session: FakeSession) -> TestClient:
    return TestClient(build_app(session))


def assert_unauthorized(response: Any) -> None:
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json() == EXPECTED_DETAIL


# --- Success ---------------------------------------------------------------


def test_valid_token_returns_the_active_user(client: TestClient) -> None:
    token = create_access_token(1)

    response = client.get("/protected", headers=bearer(token))

    assert response.status_code == 200
    assert response.json() == {"id": 1, "email": "user1@example.com"}


def test_application_settings_are_used_to_verify_tokens(
    session: FakeSession,
) -> None:
    """Regression: verification must use app.state.settings, not get_settings().

    The process environment (get_settings) holds SECRET; the application is
    built with a different key and algorithm.
    """
    custom = app_settings(secret_key="c" * 64, jwt_algorithm="HS512")
    client = TestClient(build_app(session, custom))
    custom_token = create_access_token(1, settings=custom)
    environment_token = create_access_token(1)  # signed with SECRET / HS256

    accepted = client.get("/protected", headers=bearer(custom_token))
    rejected = client.get("/protected", headers=bearer(environment_token))

    assert accepted.status_code == 200
    assert accepted.json()["id"] == 1
    assert_unauthorized(rejected)


def test_scheme_name_is_case_insensitive(client: TestClient) -> None:
    token = create_access_token(1)

    response = client.get("/protected", headers={"Authorization": f"bearer {token}"})

    assert response.status_code == 200


def test_largest_bigint_user_id_is_accepted(client: TestClient) -> None:
    response = client.get("/protected", headers=bearer(create_access_token(2**63 - 1)))

    assert response.status_code == 200
    assert response.json()["id"] == 2**63 - 1


def test_user_is_looked_up_by_the_token_subject_only(
    client: TestClient, session: FakeSession
) -> None:
    response = client.get("/protected", headers=bearer(create_access_token(2)))

    assert response.json()["id"] == 2
    (statement,) = session.statements
    sql = str(statement.compile(compile_kwargs={"literal_binds": True}))
    assert sql.startswith("SELECT ")
    assert "FROM users" in sql
    assert "users.id = 2" in sql


def test_user_id_in_request_parameters_is_ignored(client: TestClient) -> None:
    response = client.get(
        "/protected?user_id=2&id=2", headers=bearer(create_access_token(1))
    )

    assert response.status_code == 200
    assert response.json()["id"] == 1


def test_dependency_never_commits(client: TestClient, session: FakeSession) -> None:
    client.get("/protected", headers=bearer(create_access_token(1)))
    client.get("/protected", headers=bearer(create_access_token(3)))
    client.get("/protected")

    assert session.commits == 0


def test_bearer_scheme_is_documented_in_openapi(session: FakeSession) -> None:
    schemes = build_app(session).openapi()["components"]["securitySchemes"]

    assert schemes["HTTPBearer"] == {"type": "http", "scheme": "bearer"}


# --- Missing or malformed credentials ----------------------------------------


def test_missing_authorization_header_is_unauthorized(
    client: TestClient, session: FakeSession
) -> None:
    assert_unauthorized(client.get("/protected"))
    assert session.statements == []


@pytest.mark.parametrize(
    "header",
    ["Bearer", "Bearer ", "Basic dXNlcjpwYXNz", "Token abc", "abc.def.ghi", ""],
)
def test_non_bearer_authorization_header_is_unauthorized(
    client: TestClient, session: FakeSession, header: str
) -> None:
    assert_unauthorized(client.get("/protected", headers={"Authorization": header}))
    assert session.statements == []


@pytest.mark.parametrize("token", ["garbage", "a.b.c", "only.two", "...."])
def test_malformed_token_is_unauthorized(
    client: TestClient, session: FakeSession, token: str
) -> None:
    assert_unauthorized(client.get("/protected", headers=bearer(token)))
    assert session.statements == []


def test_expired_token_is_unauthorized(
    client: TestClient, session: FakeSession
) -> None:
    token = create_access_token(1, expires_delta=timedelta(seconds=-10))

    assert_unauthorized(client.get("/protected", headers=bearer(token)))
    assert session.statements == []


def test_token_signed_with_wrong_key_is_unauthorized(
    client: TestClient, session: FakeSession
) -> None:
    other = Settings(secret_key="o" * 40, database_url=DB_URL, cors_origins=CORS)
    token = create_access_token(1, settings=other)

    assert_unauthorized(client.get("/protected", headers=bearer(token)))
    assert session.statements == []


# --- Subject handling ---------------------------------------------------------


@pytest.mark.parametrize(
    "subject",
    [
        "abc",
        "user-1",
        "1.5",
        "1e3",
        "0x10",
        "-1",
        "+1",
        "0",
        "01",
        " 1",
        "1 ",
        "²",  # superscript two: str.isdigit() is True, int() fails
        "١٢",  # Arabic-Indic digits: int() accepts them, we do not
        "9223372036854775808",  # BIGINT max + 1
        "9" * 40,
    ],
)
def test_invalid_subject_is_unauthorized_without_querying(
    client: TestClient, session: FakeSession, subject: str
) -> None:
    token = create_access_token(subject)

    assert_unauthorized(client.get("/protected", headers=bearer(token)))
    assert session.statements == []


# --- Account state -------------------------------------------------------------


def test_nonexistent_user_is_unauthorized(
    client: TestClient, session: FakeSession
) -> None:
    assert_unauthorized(
        client.get("/protected", headers=bearer(create_access_token(999)))
    )
    assert len(session.statements) == 1


def test_inactive_user_is_unauthorized(client: TestClient) -> None:
    assert_unauthorized(
        client.get("/protected", headers=bearer(create_access_token(3)))
    )


def test_failures_are_indistinguishable_to_the_client(client: TestClient) -> None:
    """Unknown user, inactive user and bad token all return the same response."""
    responses = [
        client.get("/protected", headers=bearer(create_access_token(999))),
        client.get("/protected", headers=bearer(create_access_token(3))),
        client.get("/protected", headers=bearer("garbage")),
        client.get("/protected"),
    ]

    assert len({(r.status_code, r.text) for r in responses}) == 1


# --- No information leakage -----------------------------------------------------


def test_error_responses_never_contain_token_or_secret(client: TestClient) -> None:
    expired = create_access_token(1, expires_delta=timedelta(seconds=-10))
    wrong_key = create_access_token(
        1,
        settings=Settings(secret_key="o" * 40, database_url=DB_URL, cors_origins=CORS),
    )

    for token in (expired, wrong_key, "garbage.token.value"):
        response = client.get("/protected", headers=bearer(token))
        body = f"{response.text} {dict(response.headers)}"
        assert token not in body
        assert SECRET not in body
        assert "o" * 40 not in body
