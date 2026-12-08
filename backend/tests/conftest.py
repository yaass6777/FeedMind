"""Shared test fixtures and helpers.

API tests (database-free and PostgreSQL) share the settings isolation, the
client builder and the error-envelope assertion below. Database-free tests also
share ``FakeSession``; test modules import these helpers with
``from conftest import ...``.

PostgreSQL integration tests run against ``feedmind_test`` ONLY. Safety rules
enforced here:
- Tests are skipped unless ``FEEDMIND_RUN_INTEGRATION=1``.
- The URL is ``FEEDMIND_TEST_DATABASE_URL`` if set; otherwise the development
  URL's credentials with the database name *explicitly replaced* by
  ``feedmind_test``. There is never a fallback to the development database.
- Both the URL and the live ``current_database()`` must be exactly
  ``feedmind_test``, or the test session fails before touching anything.
- Each test runs inside a transaction that is always rolled back.
Credentials are never printed: only the database name appears in messages.
"""

import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine, Select, event, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import Session

from app import main
from app.core import config
from app.core.config import Settings
from app.core.security import create_access_token
from app.db.session import get_db
from app.models.user import User

TEST_DATABASE_NAME = "feedmind_test"
BACKEND_DIR = Path(__file__).resolve().parents[1]

# --- API tests: settings, clients and responses -----------------------------------------

SECRET = "s" * 40  # the key get_settings() uses under ``isolated_env``
APP_SECRET = "a" * 40  # a different key, for apps that must not use get_settings()
DB_URL = "postgresql+psycopg://user:pass@localhost:5432/feedmind_test"  # never used
CORS = "http://localhost:5173"


@pytest.fixture
def isolated_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[pytest.MonkeyPatch]:
    """Settings from known environment values only: never the real ``.env``.

    Opt in with ``pytestmark = pytest.mark.usefixtures("isolated_env")``.
    ``get_settings()`` then uses ``SECRET``, so tokens from ``auth()`` match an
    app built with ``app_settings(SECRET)``.
    """
    for name in (
        "APP_NAME",
        "APP_ENV",
        "DEBUG",
        "JWT_ALGORITHM",
        "ACCESS_TOKEN_EXPIRE_MINUTES",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SECRET_KEY", SECRET)
    monkeypatch.setenv("DATABASE_URL", DB_URL)
    monkeypatch.setenv("CORS_ORIGINS", CORS)
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    config.get_settings.cache_clear()
    main._default_app.cache_clear()
    yield monkeypatch
    config.get_settings.cache_clear()
    main._default_app.cache_clear()


def app_settings(secret_key: str = APP_SECRET) -> Settings:
    """Settings for an app under test, by default with a key of its own."""
    return Settings(secret_key=secret_key, database_url=DB_URL, cors_origins=CORS)


def api_client(session: Any, settings: Settings) -> TestClient:
    """A client for the full application, with ``get_db`` yielding ``session``.

    Unexpected exceptions become the 500 response a real client would receive.
    """
    app = main.create_app(settings)
    app.dependency_overrides[get_db] = lambda: session
    return TestClient(app, raise_server_exceptions=False)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def auth(user_id: int = 7) -> dict[str, str]:
    """Bearer header for ``user_id``, signed with ``get_settings()``'s key."""
    return bearer(create_access_token(user_id))


def assert_error(
    response: Any, status: int, code: str, message: str | None = None
) -> dict[str, Any]:
    """Assert the ``{"error": {...}}`` envelope; return the error object."""
    assert response.status_code == status, response.text
    body = response.json()
    assert list(body) == ["error"]
    assert body["error"]["code"] == code
    if message is not None:
        assert body["error"]["message"] == message
    return body["error"]


# --- Database-free tests -----------------------------------------------------------------


class FakeSession:
    """Answers ``get_current_user``'s lookup by id; counts commits and rollbacks
    and records any other Session method the code calls."""

    def __init__(self, *users: User) -> None:
        self.users = list(users)
        self.scalar_calls = 0
        self.commits = 0
        self.rollbacks = 0
        self.other_calls: list[str] = []

    def scalar(self, statement: Select[Any]) -> User | None:
        self.scalar_calls += 1
        (user_id,) = statement.compile().params.values()
        return next((u for u in self.users if u.id == user_id), None)

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1

    def __getattr__(self, name: str) -> Any:
        def record(*args: Any, **kwargs: Any) -> None:
            self.other_calls.append(name)

        return record


def compiled(statement: Any) -> tuple[str, dict[str, Any]]:
    """A statement's PostgreSQL SQL (whitespace flattened) and its parameters."""
    result = statement.compile(dialect=postgresql.dialect())
    return " ".join(str(result).split()), result.params


# --- PostgreSQL integration tests -------------------------------------------------------


@pytest.fixture
def session(test_db: Connection) -> Iterator[Session]:
    """An ORM session inside the test transaction: ``commit()`` only releases a
    SAVEPOINT, and everything is rolled back with ``test_db``."""
    with Session(bind=test_db, join_transaction_mode="create_savepoint") as session:
        yield session


def statements_during(test_db: Connection, action: Callable[[], Any]) -> list[str]:
    """The SQL sent on ``test_db`` while ``action`` runs, whitespace flattened.

    SAVEPOINT and RELEASE are left out: they come from the test's own session
    nesting, not from the code under test.
    """
    statements: list[str] = []

    def record(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        flat = " ".join(statement.split())
        if not flat.upper().startswith(("SAVEPOINT", "RELEASE")):
            statements.append(flat)

    event.listen(test_db, "before_cursor_execute", record)
    try:
        action()
    finally:
        event.remove(test_db, "before_cursor_execute", record)
    return statements


def migration_head() -> str:
    """The single Alembic head revision; feedmind_test must be migrated to it."""
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    (head,) = ScriptDirectory.from_config(
        Config(str(BACKEND_DIR / "alembic.ini"))
    ).get_heads()
    return head


EXPECTED_REVISION = migration_head()


def _resolve_test_database_url() -> URL:
    from app.core.config import ROOT_ENV_FILE, Settings

    explicit = os.environ.get("FEEDMIND_TEST_DATABASE_URL")
    if explicit:
        url = make_url(explicit)
    else:
        development = Settings(_env_file=ROOT_ENV_FILE).database_url.get_secret_value()
        url = make_url(development).set(database=TEST_DATABASE_NAME)
    if url.database != TEST_DATABASE_NAME:
        pytest.fail(
            f"Refusing to run: integration database is {url.database!r}, "
            f"not {TEST_DATABASE_NAME!r}."
        )
    return url


@pytest.fixture(scope="session")
def test_db_engine() -> Iterator[Engine]:
    """Engine for feedmind_test, built with the application's engine factory."""
    if os.environ.get("FEEDMIND_RUN_INTEGRATION") != "1":
        pytest.skip("set FEEDMIND_RUN_INTEGRATION=1 with PostgreSQL running to enable")

    from app.core.config import ROOT_ENV_FILE, Settings
    from app.db.session import create_db_engine

    url = _resolve_test_database_url()
    settings = Settings(
        _env_file=ROOT_ENV_FILE,
        database_url=url.render_as_string(hide_password=False),
    )
    engine = create_db_engine(settings)
    try:
        with engine.connect() as connection:
            current = connection.execute(text("SELECT current_database()")).scalar()
            if current != TEST_DATABASE_NAME:
                pytest.fail(f"Refusing to run: connected to {current!r}.")
            revision = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar()
            if revision != EXPECTED_REVISION:
                pytest.fail(
                    f"{TEST_DATABASE_NAME} is at revision {revision!r}; "
                    f"apply {EXPECTED_REVISION} before running integration tests."
                )
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def test_db(test_db_engine: Engine) -> Iterator[Connection]:
    """A connection whose transaction is always rolled back (no leftover rows)."""
    with test_db_engine.connect() as connection:
        transaction = connection.begin()
        try:
            yield connection
        finally:
            transaction.rollback()
