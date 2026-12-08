"""Unit tests for ``/categories`` and ``/users/me/preferences`` (no database needed).

``get_db`` is overridden with a fake session that answers the authentication
lookup and counts commits and rollbacks. The category and preference repository
functions are replaced by in-memory fakes, so the real services and routes run.
Real SQL is covered in test_postgres_preferences.py.
"""

from typing import Any

import pytest
from conftest import (
    SECRET,
    FakeSession,
    api_client,
    app_settings,
    assert_error,
    auth,
    compiled,
)
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import OperationalError

from app.models import Category, User
from app.repositories import category as category_repository
from app.repositories import user_preference as user_preference_repository
from app.services import category as category_service
from app.services import preference as preference_service

pytestmark = pytest.mark.usefixtures("isolated_env")

CATEGORIES = "/api/v1/categories"
PREFERENCES = "/api/v1/users/me/preferences"
CATALOG = {
    1: Category(id=1, name="Technology", slug="technology", description="Tech"),
    2: Category(id=2, name="Programming", slug="programming", description=None),
    3: Category(id=3, name="AI", slug="artificial-intelligence", description="AI"),
}


class FakeStore:
    """In-memory categories and preferences behind the repository functions."""

    def __init__(self) -> None:
        self.selected: dict[int, set[int]] = {7: {1}, 8: {2}}
        self.calls: list[tuple[str, Any]] = []
        self.replace_error: Exception | None = None

    # category_repository.*
    def list_all(self, db: Any) -> list[Category]:
        self.calls.append(("list_all", None))
        return [CATALOG[key] for key in sorted(CATALOG)]

    def get_by_ids(self, db: Any, *, category_ids: list[int]) -> list[Category]:
        self.calls.append(("get_by_ids", list(category_ids)))
        return [CATALOG[key] for key in sorted(category_ids) if key in CATALOG]

    # user_preference_repository.*
    def list_categories_for_user(self, db: Any, *, user_id: int) -> list[Category]:
        self.calls.append(("list_for_user", user_id))
        return [CATALOG[key] for key in sorted(self.selected.get(user_id, ()))]

    def lock_owner(self, db: Any, *, user_id: int) -> bool:
        self.calls.append(("lock", user_id))
        return True

    def replace_for_user(
        self, db: Any, *, user_id: int, category_ids: list[int]
    ) -> None:
        self.calls.append(("replace", (user_id, list(category_ids))))
        if self.replace_error is not None:
            raise self.replace_error
        self.selected[user_id] = set(category_ids)


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> FakeStore:
    fake = FakeStore()
    for name in ("list_all", "get_by_ids"):
        monkeypatch.setattr(category_repository, name, getattr(fake, name))
    for name in ("list_categories_for_user", "lock_owner", "replace_for_user"):
        monkeypatch.setattr(user_preference_repository, name, getattr(fake, name))
    return fake


@pytest.fixture
def session() -> FakeSession:
    return FakeSession(
        User(
            id=7, name="Ada", email="ada@example.com", password_hash="x", is_active=True
        ),
        User(
            id=8, name="Bob", email="bob@example.com", password_hash="x", is_active=True
        ),
        User(
            id=9, name="Gone", email="g@example.com", password_hash="x", is_active=False
        ),
    )


@pytest.fixture
def client(session: FakeSession, store: FakeStore) -> TestClient:
    return api_client(session, app_settings(SECRET))


def put(client: TestClient, body: Any, user_id: int = 7) -> Any:
    return client.put(PREFERENCES, json=body, headers=auth(user_id))


# --- Authentication ---------------------------------------------------------------------

ENDPOINTS = [("get", CATEGORIES), ("get", PREFERENCES), ("put", PREFERENCES)]


@pytest.mark.parametrize(("method", "url"), ENDPOINTS)
@pytest.mark.parametrize(
    "credential",
    ["missing", "malformed", 9, 404],
    ids=["missing", "malformed", "inactive-user", "unknown-user"],
)
def test_every_endpoint_requires_an_active_user(
    client: TestClient,
    store: FakeStore,
    session: FakeSession,
    method: str,
    url: str,
    credential: str | int,
) -> None:
    if credential == "missing":
        headers = {}
    elif credential == "malformed":
        headers = {"Authorization": "Bearer not-a-token"}
    else:
        headers = auth(int(credential))

    response = client.request(method, url, json={"category_ids": [1]}, headers=headers)

    assert_error(response, 401, "UNAUTHORIZED", "Could not validate credentials")
    assert store.calls == []
    assert (session.commits, session.rollbacks) == (0, 0)


# --- Categories -------------------------------------------------------------------------


def test_categories_are_listed_in_order_with_their_details(
    client: TestClient, store: FakeStore, session: FakeSession
) -> None:
    response = client.get(CATEGORIES, headers=auth())

    assert response.status_code == 200
    assert response.json() == {
        "data": [
            {
                "id": 1,
                "name": "Technology",
                "slug": "technology",
                "description": "Tech",
            },
            {
                "id": 2,
                "name": "Programming",
                "slug": "programming",
                "description": None,
            },
            {
                "id": 3,
                "name": "AI",
                "slug": "artificial-intelligence",
                "description": "AI",
            },
        ]
    }
    assert store.calls == [("list_all", None)]
    assert (session.commits, session.rollbacks) == (0, 0)


def test_the_category_repository_orders_by_id() -> None:
    captured: list[Any] = []

    class Capture:
        def scalars(self, statement: Any) -> list[Any]:
            captured.append(statement)
            return []

    category_repository.list_all(Capture())
    category_repository.get_by_ids(Capture(), category_ids=[3, 1])

    for statement in captured:
        sql = str(statement.compile(dialect=postgresql.dialect()))
        assert sql.rstrip().endswith("ORDER BY categories.id")
    assert category_repository.get_by_ids(Capture(), category_ids=[]) == []
    assert len(captured) == 2  # an empty id list issues no query


def test_category_service_passes_the_catalog_through(store: FakeStore) -> None:
    assert [c.id for c in category_service.list_categories(object())] == [1, 2, 3]


# --- Reading preferences ----------------------------------------------------------------


def test_preferences_show_the_current_users_selection(
    client: TestClient, store: FakeStore, session: FakeSession
) -> None:
    response = client.get(PREFERENCES, headers=auth(7))

    assert response.status_code == 200
    assert response.json() == {
        "data": {"categories": [{"id": 1, "name": "Technology", "slug": "technology"}]}
    }
    assert store.calls == [("list_for_user", 7)]
    assert (session.commits, session.rollbacks) == (0, 0)


def test_an_empty_selection_is_an_empty_list(
    client: TestClient, store: FakeStore
) -> None:
    store.selected.pop(7)

    assert client.get(PREFERENCES, headers=auth()).json() == {
        "data": {"categories": []}
    }


# --- Replacing preferences --------------------------------------------------------------


def test_replacing_validates_then_locks_then_writes_then_commits(
    client: TestClient, store: FakeStore, session: FakeSession
) -> None:
    response = put(client, {"category_ids": [3, 1, 3, 1]})

    assert response.status_code == 200
    assert [c["id"] for c in response.json()["data"]["categories"]] == [1, 3]
    assert store.calls == [
        ("get_by_ids", [1, 3]),  # de-duplicated and sorted
        ("lock", 7),
        ("replace", (7, [1, 3])),
        ("list_for_user", 7),  # read back after the commit
    ]
    assert (session.commits, session.rollbacks) == (1, 0)
    assert store.selected[8] == {2}  # other users untouched


def test_an_empty_list_clears_the_selection(
    client: TestClient, store: FakeStore, session: FakeSession
) -> None:
    response = put(client, {"category_ids": []})

    assert response.json() == {"data": {"categories": []}}
    assert ("replace", (7, [])) in store.calls
    assert store.selected[7] == set()
    assert session.commits == 1


def test_unknown_categories_are_rejected_before_anything_changes(
    client: TestClient, store: FakeStore, session: FakeSession
) -> None:
    response = put(client, {"category_ids": [1, 99]})

    assert_error(
        response,
        422,
        "UNKNOWN_CATEGORY",
        "One or more of the selected categories do not exist.",
    )
    assert store.calls == [("get_by_ids", [1, 99])]
    assert store.selected[7] == {1}
    assert (session.commits, session.rollbacks) == (0, 1)


def test_a_database_failure_rolls_back_and_is_hidden(
    client: TestClient, store: FakeStore, session: FakeSession
) -> None:
    store.replace_error = OperationalError("DELETE FROM user_preferences", {}, None)

    response = put(client, {"category_ids": [2]})

    assert response.status_code == 500
    assert "user_preferences" not in response.text
    assert (session.commits, session.rollbacks) == (0, 1)


def test_the_user_id_comes_from_the_token_only(
    client: TestClient, store: FakeStore
) -> None:
    put(client, {"category_ids": [3]}, user_id=8)

    assert store.selected == {7: {1}, 8: {3}}


@pytest.mark.parametrize(
    "body",
    [
        {"category_ids": [1], "user_id": 8},  # no choosing the user
        {"category_ids": ["1"]},  # strings are not ids
        {"category_ids": [True]},  # nor are booleans
        {"category_ids": [1.0]},
        {"category_ids": [0]},
        {"category_ids": [-1]},
        {"category_ids": [2**63]},
        {"category_ids": None},
        {"category_ids": "1,2"},
        {"category_ids": list(range(1, 102))},  # over MAX_PREFERENCE_IDS
        {},
        [1, 2],
        None,
    ],
)
def test_malformed_bodies_are_rejected_without_echoing_input(
    client: TestClient, store: FakeStore, session: FakeSession, body: Any
) -> None:
    response = put(client, body)

    assert_error(response, 422, "VALIDATION_ERROR")
    assert "1,2" not in response.text  # submitted values are not echoed
    assert store.calls == []
    assert (session.commits, session.rollbacks) == (0, 0)


def test_one_hundred_ids_are_accepted(client: TestClient, store: FakeStore) -> None:
    response = put(client, {"category_ids": [1, 2, 3] * 33 + [1]})

    assert response.status_code == 200
    assert store.calls[0] == ("get_by_ids", [1, 2, 3])


def test_service_rolls_back_unknown_ids_without_locking(store: FakeStore) -> None:
    session = FakeSession()

    with pytest.raises(preference_service.UnknownCategoryError):
        preference_service.replace_preferences(session, user_id=7, category_ids=[5])

    assert [name for name, _ in store.calls] == ["get_by_ids"]
    assert (session.commits, session.rollbacks) == (0, 1)


def test_get_preferences_never_commits(store: FakeStore) -> None:
    session = FakeSession()

    preference_service.get_preferences(session, user_id=7)

    assert (session.commits, session.rollbacks, session.other_calls) == (0, 0, [])


# --- Real repository statements (compiled, not executed) --------------------------------


class Recorder:
    def __init__(self) -> None:
        self.statements: list[Any] = []

    def execute(self, statement: Any) -> None:
        self.statements.append(statement)

    def scalar(self, statement: Any) -> int:
        self.statements.append(statement)
        return 7

    def scalars(self, statement: Any) -> list[Any]:
        self.statements.append(statement)
        return []


@pytest.fixture
def real_repository() -> Any:
    # These tests do not use the ``store`` fixture, so the functions are real.
    return user_preference_repository


def test_lock_owner_takes_a_no_key_update_lock_on_the_user(real_repository) -> None:
    db = Recorder()

    assert real_repository.lock_owner(db, user_id=7) is True

    sql, params = compiled(db.statements[0])
    assert sql.startswith("SELECT users.id FROM users WHERE users.id =")
    assert sql.endswith("FOR NO KEY UPDATE")
    assert list(params.values()) == [7]


def test_replace_deletes_the_rest_and_inserts_ignoring_conflicts(
    real_repository,
) -> None:
    db = Recorder()

    real_repository.replace_for_user(db, user_id=7, category_ids=[3, 1, 3])

    delete_sql, delete_params = compiled(db.statements[0])
    insert_sql, insert_params = compiled(db.statements[1])
    assert delete_sql.startswith("DELETE FROM user_preferences WHERE")
    assert "user_preferences.user_id = " in delete_sql
    assert "NOT IN" in delete_sql
    assert 7 in delete_params.values()
    assert insert_sql.startswith("INSERT INTO user_preferences")
    assert insert_sql.endswith(
        "ON CONFLICT ON CONSTRAINT uq_user_preferences_user_id_category_id DO NOTHING"
    )
    assert sorted(v for k, v in insert_params.items() if "category_id" in k) == [1, 3]
    assert {v for k, v in insert_params.items() if "user_id" in k} == {7}


def test_replace_with_nothing_deletes_every_row_of_that_user_only(
    real_repository,
) -> None:
    db = Recorder()

    real_repository.replace_for_user(db, user_id=7, category_ids=[])

    assert len(db.statements) == 1
    sql, params = compiled(db.statements[0])
    assert sql == (
        "DELETE FROM user_preferences"
        " WHERE user_preferences.user_id = %(user_id_1)s::BIGINT"
    )
    assert params == {"user_id_1": 7}


def test_listing_a_users_preferences_is_scoped_and_ordered(real_repository) -> None:
    db = Recorder()

    real_repository.list_categories_for_user(db, user_id=7)

    sql, params = compiled(db.statements[0])
    assert (
        "JOIN user_preferences ON user_preferences.category_id = categories.id" in sql
    )
    assert "WHERE user_preferences.user_id = " in sql
    assert sql.endswith("ORDER BY categories.id")
    assert list(params.values()) == [7]


# --- OpenAPI ----------------------------------------------------------------------------


def test_openapi_documents_the_endpoints(client: TestClient) -> None:
    paths = client.app.openapi()["paths"]
    categories = paths[CATEGORIES]["get"]
    read = paths[PREFERENCES]["get"]
    replace = paths[PREFERENCES]["put"]

    assert set(paths[CATEGORIES]) == {"get"}
    assert set(paths[PREFERENCES]) == {"get", "put"}
    assert set(categories["responses"]) == {"200", "401"}
    assert set(read["responses"]) == {"200", "401"}
    assert set(replace["responses"]) == {"200", "401", "422"}
    for operation in (categories, read, replace):
        assert operation["security"] == [{"HTTPBearer": []}]
    assert "requestBody" in replace
