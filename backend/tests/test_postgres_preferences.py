"""``/categories`` and ``/users/me/preferences`` against real PostgreSQL.

Opt-in and feedmind_test only. Everything runs inside the ``test_db`` fixture's
always-rolled-back transaction; setup and service commits only release the
session's SAVEPOINT.
"""

from itertools import count
from typing import Any

import pytest
from conftest import api_client, app_settings, statements_during
from fastapi.testclient import TestClient
from sqlalchemy import Connection, select, text
from sqlalchemy.orm import Session

from app.core.security import create_access_token
from app.models import User, UserPreference
from app.repositories import user_preference as user_preference_repository
from app.services import preference as preference_service

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("isolated_env")]

CATEGORIES = "/api/v1/categories"
PREFERENCES = "/api/v1/users/me/preferences"
TECH, PROGRAMMING, AI = 1, 2, 3
_sequence = count(1)


@pytest.fixture
def client(session: Session) -> TestClient:
    return api_client(session, app_settings())


def make_user(session: Session) -> User:
    token = next(_sequence)
    user = User(
        name=f"Chooser {token}",
        email=f"chooser-{token}@example.com",
        password_hash="not-a-real-hash",
    )
    session.add(user)
    session.commit()
    return user


@pytest.fixture
def reader(session: Session) -> User:
    return make_user(session)


@pytest.fixture
def other(session: Session) -> User:
    return make_user(session)


def auth(user: User) -> dict[str, str]:
    token = create_access_token(user.id, settings=app_settings())
    return {"Authorization": f"Bearer {token}"}


def stored(test_db: Connection, user: User | int) -> list[int]:
    """The user's preference rows as committed to the test transaction."""
    user_id = user if isinstance(user, int) else user.id
    rows = test_db.execute(
        text(
            "SELECT category_id FROM user_preferences"
            " WHERE user_id = :user_id ORDER BY category_id"
        ),
        {"user_id": user_id},
    )
    return [row.category_id for row in rows]


def put(client: TestClient, user: User, body: Any) -> Any:
    return client.put(PREFERENCES, json=body, headers=auth(user))


def chosen_ids(response: Any) -> list[int]:
    assert response.status_code == 200, response.text
    return [category["id"] for category in response.json()["data"]["categories"]]


# --- Categories -------------------------------------------------------------------------


def test_categories_are_the_stored_categories_ordered_by_id(
    client: TestClient, test_db: Connection, reader: User
) -> None:
    expected = [
        {
            "id": row.id,
            "name": row.name,
            "slug": row.slug,
            "description": row.description,
        }
        for row in test_db.execute(
            text("SELECT id, name, slug, description FROM categories ORDER BY id")
        )
    ]

    response = client.get(CATEGORIES, headers=auth(reader))

    assert response.status_code == 200
    assert response.json() == {"data": expected}
    assert len(expected) == 8
    assert expected[0]["slug"] == "technology"


def test_categories_require_authentication(client: TestClient) -> None:
    assert client.get(CATEGORIES).status_code == 401


# --- Reading and replacing preferences --------------------------------------------------


def test_a_new_user_has_no_preferences(client: TestClient, reader: User) -> None:
    response = client.get(PREFERENCES, headers=auth(reader))

    assert response.status_code == 200
    assert response.json() == {"data": {"categories": []}}


def test_replacing_stores_each_category_once_in_id_order(
    client: TestClient, test_db: Connection, reader: User
) -> None:
    response = put(client, reader, {"category_ids": [AI, TECH, AI, TECH]})

    assert chosen_ids(response) == [TECH, AI]
    assert response.json()["data"]["categories"][0] == {
        "id": TECH,
        "name": "Technology",
        "slug": "technology",
    }
    assert stored(test_db, reader) == [TECH, AI]
    assert chosen_ids(client.get(PREFERENCES, headers=auth(reader))) == [TECH, AI]


def test_replacing_swaps_the_whole_selection_and_keeps_unchanged_rows(
    client: TestClient, session: Session, test_db: Connection, reader: User
) -> None:
    put(client, reader, {"category_ids": [TECH, AI]})
    kept_before = session.scalar(
        select(UserPreference.id).where(
            UserPreference.user_id == reader.id, UserPreference.category_id == AI
        )
    )

    response = put(client, reader, {"category_ids": [AI, PROGRAMMING]})

    assert chosen_ids(response) == [PROGRAMMING, AI]
    assert stored(test_db, reader) == [PROGRAMMING, AI]
    kept_after = session.scalar(
        select(UserPreference.id).where(
            UserPreference.user_id == reader.id, UserPreference.category_id == AI
        )
    )
    assert kept_after == kept_before  # the AI row was kept, not recreated


def test_an_empty_selection_clears_every_preference(
    client: TestClient, test_db: Connection, reader: User
) -> None:
    put(client, reader, {"category_ids": [TECH, PROGRAMMING, AI]})

    assert chosen_ids(put(client, reader, {"category_ids": []})) == []
    assert stored(test_db, reader) == []


def test_resubmitting_the_same_selection_is_harmless(
    client: TestClient, test_db: Connection, reader: User
) -> None:
    put(client, reader, {"category_ids": [TECH, AI]})

    assert chosen_ids(put(client, reader, {"category_ids": [AI, TECH]})) == [TECH, AI]
    assert stored(test_db, reader) == [TECH, AI]


def test_a_pre_existing_row_does_not_cause_a_uniqueness_failure(
    session: Session, test_db: Connection, reader: User
) -> None:
    # Simulates a concurrent request having inserted the row first: the insert
    # meets it and is skipped instead of violating the unique constraint.
    session.add(UserPreference(user_id=reader.id, category_id=AI))
    session.commit()

    user_preference_repository.replace_for_user(
        session, user_id=reader.id, category_ids=[TECH, AI]
    )

    assert stored(test_db, reader) == [TECH, AI]


def test_replacement_locks_the_users_row_without_blocking_foreign_keys(
    client: TestClient, test_db: Connection, reader: User
) -> None:
    headers = auth(reader)

    statements = statements_during(
        test_db,
        lambda: client.put(PREFERENCES, json={"category_ids": [TECH]}, headers=headers),
    )

    locks = [s for s in statements if "FOR NO KEY UPDATE" in s]
    assert len(locks) == 1
    assert locks[0].startswith("SELECT users.id FROM users WHERE users.id =")
    # The lock is taken after validation and before any change.
    lock_at = statements.index(locks[0])
    first_write = min(
        index
        for index, statement in enumerate(statements)
        if statement.startswith(("DELETE", "INSERT"))
    )
    validation_at = next(
        index
        for index, statement in enumerate(statements)
        if statement.startswith("SELECT categories.")
    )
    assert validation_at < lock_at < first_write


# --- Invalid requests change nothing ----------------------------------------------------


def test_an_unknown_category_is_rejected_and_nothing_changes(
    client: TestClient, test_db: Connection, reader: User
) -> None:
    put(client, reader, {"category_ids": [TECH]})
    headers = auth(reader)
    reader_id = reader.id
    responses: list[Any] = []

    statements = statements_during(
        test_db,
        lambda: responses.append(
            client.put(
                PREFERENCES,
                json={"category_ids": [AI, 987_654_321]},
                headers=headers,
            )
        ),
    )

    assert responses[0].status_code == 422
    assert responses[0].json() == {
        "error": {
            "code": "UNKNOWN_CATEGORY",
            "message": "One or more of the selected categories do not exist.",
        }
    }
    writes = [s for s in statements if s.startswith(("DELETE", "INSERT", "UPDATE"))]
    assert writes == []
    assert not [s for s in statements if "FOR NO KEY UPDATE" in s]
    assert stored(test_db, reader_id) == [TECH]


@pytest.mark.parametrize(
    "body",
    [
        {"category_ids": ["1"]},
        {"category_ids": [True]},
        {"category_ids": [0]},
        {"category_ids": [1.0]},
        {"category_ids": None},
        {},
        {"category_ids": [TECH], "user_id": 1},
        {"category_ids": list(range(1, 102))},
        [TECH],
    ],
)
def test_malformed_bodies_are_rejected_and_nothing_changes(
    client: TestClient, test_db: Connection, reader: User, body: Any
) -> None:
    put(client, reader, {"category_ids": [AI]})

    response = put(client, reader, body)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert stored(test_db, reader) == [AI]


def test_a_failure_during_replacement_rolls_everything_back(
    session: Session,
    test_db: Connection,
    reader: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reader_id = reader.id
    preference_service.replace_preferences(
        session, user_id=reader_id, category_ids=[TECH, AI]
    )
    real = user_preference_repository.replace_for_user

    def replace_then_fail(*args: Any, **kwargs: Any) -> None:
        real(*args, **kwargs)
        raise RuntimeError("simulated failure after the rows were changed")

    monkeypatch.setattr(
        user_preference_repository, "replace_for_user", replace_then_fail
    )

    with pytest.raises(RuntimeError, match="simulated failure"):
        preference_service.replace_preferences(
            session, user_id=reader_id, category_ids=[PROGRAMMING]
        )

    # The rows were deleted and inserted before the failure; rollback undid both.
    assert stored(test_db, reader_id) == [TECH, AI]
    assert preference_service.get_preferences(session, user_id=reader_id)[0].id == TECH


# --- Ownership --------------------------------------------------------------------------


def test_each_user_only_reads_and_replaces_their_own_selection(
    client: TestClient, test_db: Connection, reader: User, other: User
) -> None:
    put(client, other, {"category_ids": [PROGRAMMING]})

    put(client, reader, {"category_ids": [TECH, AI]})
    put(client, reader, {"category_ids": []})

    assert stored(test_db, other) == [PROGRAMMING]
    assert chosen_ids(client.get(PREFERENCES, headers=auth(other))) == [PROGRAMMING]
    assert chosen_ids(client.get(PREFERENCES, headers=auth(reader))) == []


def test_preferences_require_authentication(client: TestClient) -> None:
    assert client.get(PREFERENCES).status_code == 401
    assert client.put(PREFERENCES, json={"category_ids": []}).status_code == 401
