"""``/api/v1/users/me/sources`` against real PostgreSQL (opt-in, feedmind_test only).

Users, sources and subscriptions are created inside the fixture's always-rolled-back
transaction; the services' commit()/rollback() act on SAVEPOINTs. Pre-existing
sources and subscriptions are neutralised first (also rolled back), so the tests
never depend on seed data.

The fixture helpers *commit* (which only releases the session's SAVEPOINT): data
set up by a test must survive a service rollback, exactly as committed rows do in
production. With a bare flush, a 404/409 path's rollback would also erase the
test's own users and subscriptions.
"""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from itertools import count
from typing import Any

import pytest
from conftest import api_client, app_settings, statements_during
from fastapi.testclient import TestClient
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.security import create_access_token
from app.models import Source, User, UserSource
from app.repositories import source as source_repository

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("isolated_env")]

URL = "/api/v1/users/me/sources"
LEAK_MARKERS = (
    "uq_user_sources",
    "duplicate key",
    "violates",
    "INSERT INTO",
    "psycopg",
)
_sequence = count(1)


@pytest.fixture
def settings() -> Settings:
    return app_settings()


@pytest.fixture
def session(test_db: Connection) -> Iterator[Session]:
    test_db.execute(text("UPDATE sources SET is_active = false"))
    with Session(bind=test_db, join_transaction_mode="create_savepoint") as session:
        yield session


@pytest.fixture
def client(session: Session, settings: Settings) -> TestClient:
    return api_client(session, settings)


def make_user(session: Session) -> User:
    token = next(_sequence)
    user = User(
        name=f"Reader {token}",
        email=f"reader-{token}@example.com",
        password_hash="not-a-real-hash",
    )
    session.add(user)
    session.commit()  # releases the SAVEPOINT only; see module docstring
    return user


def make_source(session: Session, name: str, *, is_active: bool = True) -> Source:
    token = next(_sequence)
    source = Source(
        name=name,
        feed_url=f"https://feeds.example.com/{token}/rss",
        website_url=f"https://example.com/{token}",
        category_id=1,
        is_active=is_active,
        etag='W/"internal-etag"',
    )
    session.add(source)
    session.commit()  # releases the SAVEPOINT only; see module docstring
    return source


def subscribe(
    session: Session, user: User, source: Source, *, at: datetime | None = None
) -> UserSource:
    subscription = UserSource(user_id=user.id, source_id=source.id)
    if at is not None:
        subscription.followed_at = at
    session.add(subscription)
    session.commit()  # releases the SAVEPOINT only; see module docstring
    return subscription


def bearer(user: User, settings: Settings) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {create_access_token(user.id, settings=settings)}"
    }


@pytest.fixture
def ada(session: Session) -> User:
    return make_user(session)


@pytest.fixture
def bob(session: Session) -> User:
    return make_user(session)


def follow_rows(test_db: Connection, user: User | None = None) -> list[tuple[int, int]]:
    query = "SELECT user_id, source_id FROM user_sources"
    params: dict[str, Any] = {}
    if user is not None:
        query += " WHERE user_id = :user_id"
        params["user_id"] = user.id
    return [
        tuple(row) for row in test_db.execute(text(query + " ORDER BY 1, 2"), params)
    ]


def source_row(test_db: Connection, source_id: int) -> dict[str, Any]:
    result = test_db.execute(
        text("SELECT sources.*, xmin::text AS version FROM sources WHERE id = :id"),
        {"id": source_id},
    ).mappings()
    return dict(result.one())


# --- Follow ------------------------------------------------------------------------------------


def test_user_can_follow_an_active_source(
    client: TestClient,
    test_db: Connection,
    ada: User,
    settings: Settings,
    session: Session,
) -> None:
    source = make_source(session, "Ars Technica")

    response = client.post(f"{URL}/{source.id}", headers=bearer(ada, settings))

    assert response.status_code == 201
    data = response.json()["data"]
    assert data["id"] == source.id
    assert data["is_active"] is True
    assert data["category"] == {"id": 1, "name": "Technology", "slug": "technology"}
    assert follow_rows(test_db, ada) == [(ada.id, source.id)]
    stored = test_db.execute(
        text(
            "SELECT followed_at FROM user_sources WHERE user_id = :u AND source_id = :s"
        ),
        {"u": ada.id, "s": source.id},
    ).scalar_one()
    returned = datetime.fromisoformat(data["followed_at"])
    assert returned.utcoffset() == timedelta(0)
    assert returned == stored
    assert "internal-etag" not in response.text


def test_cannot_follow_an_inactive_source(
    client: TestClient,
    test_db: Connection,
    ada: User,
    settings: Settings,
    session: Session,
) -> None:
    source = make_source(session, "Dormant", is_active=False)

    response = client.post(f"{URL}/{source.id}", headers=bearer(ada, settings))

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "SOURCE_NOT_FOUND"
    assert follow_rows(test_db, ada) == []


def test_cannot_follow_a_nonexistent_source(
    client: TestClient,
    test_db: Connection,
    ada: User,
    settings: Settings,
    session: Session,
) -> None:
    source = make_source(session, "Real")

    for missing in (source.id + 1_000_000, 2**63 - 1):
        response = client.post(f"{URL}/{missing}", headers=bearer(ada, settings))
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "SOURCE_NOT_FOUND"
    assert follow_rows(test_db, ada) == []


def test_duplicate_follow_is_rejected(
    client: TestClient,
    test_db: Connection,
    ada: User,
    settings: Settings,
    session: Session,
) -> None:
    source = make_source(session, "Once")
    assert (
        client.post(f"{URL}/{source.id}", headers=bearer(ada, settings)).status_code
        == 201
    )

    response = client.post(f"{URL}/{source.id}", headers=bearer(ada, settings))

    assert response.status_code == 409
    assert response.json() == {
        "error": {
            "code": "ALREADY_FOLLOWING",
            "message": "You already follow this source.",
        }
    }
    assert follow_rows(test_db, ada) == [(ada.id, source.id)]


def test_lost_race_hits_the_real_unique_constraint_and_rolls_back(
    client: TestClient,
    test_db: Connection,
    ada: User,
    settings: Settings,
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Blind the up-front check, as if a concurrent request had not committed yet."""
    earlier = make_source(session, "Earlier")
    raced = make_source(session, "Raced")
    assert (
        client.post(f"{URL}/{earlier.id}", headers=bearer(ada, settings)).status_code
        == 201
    )
    assert (
        client.post(f"{URL}/{raced.id}", headers=bearer(ada, settings)).status_code
        == 201
    )
    real_get_active = source_repository.get_active

    def blind(db: Session, *, source_id: int, user_id: int):
        found = real_get_active(db, source_id=source_id, user_id=user_id)
        return None if found is None else (found[0], False)  # "not following yet"

    monkeypatch.setattr(source_repository, "get_active", blind)

    response = client.post(f"{URL}/{raced.id}", headers=bearer(ada, settings))

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "ALREADY_FOLLOWING"
    for marker in LEAK_MARKERS:
        assert marker not in response.text
    # Only the failed INSERT was undone; earlier follows are intact and the session
    # is still usable for further work.
    assert follow_rows(test_db, ada) == sorted(
        [(ada.id, earlier.id), (ada.id, raced.id)]
    )
    monkeypatch.undo()
    another = make_source(session, "Another")
    assert (
        client.post(f"{URL}/{another.id}", headers=bearer(ada, settings)).status_code
        == 201
    )
    assert len(follow_rows(test_db, ada)) == 3


def test_users_follow_the_same_source_independently(
    client: TestClient,
    test_db: Connection,
    ada: User,
    bob: User,
    settings: Settings,
    session: Session,
) -> None:
    source = make_source(session, "Shared")

    assert (
        client.post(f"{URL}/{source.id}", headers=bearer(ada, settings)).status_code
        == 201
    )
    assert (
        client.post(f"{URL}/{source.id}", headers=bearer(bob, settings)).status_code
        == 201
    )

    assert follow_rows(test_db) == sorted([(ada.id, source.id), (bob.id, source.id)])


# --- Isolation ------------------------------------------------------------------------------------


def test_users_cannot_see_each_others_subscriptions(
    client: TestClient, ada: User, bob: User, settings: Settings, session: Session
) -> None:
    mine = make_source(session, "Ada's")
    theirs = make_source(session, "Bob's")
    subscribe(session, ada, mine)
    subscribe(session, bob, theirs)

    ada_view = client.get(URL, headers=bearer(ada, settings)).json()["data"]
    bob_view = client.get(URL, headers=bearer(bob, settings)).json()["data"]

    assert [item["id"] for item in ada_view["items"]] == [mine.id]
    assert ada_view["total"] == 1
    assert [item["id"] for item in bob_view["items"]] == [theirs.id]


def test_user_cannot_unfollow_another_users_subscription(
    client: TestClient,
    test_db: Connection,
    ada: User,
    bob: User,
    settings: Settings,
    session: Session,
) -> None:
    source = make_source(session, "Bob's only")
    subscribe(session, bob, source)

    response = client.delete(f"{URL}/{source.id}", headers=bearer(ada, settings))

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOLLOWING"
    assert follow_rows(test_db) == [(bob.id, source.id)]


# --- Unfollow ------------------------------------------------------------------------------------


def test_unfollow_removes_only_the_subscription(
    client: TestClient,
    test_db: Connection,
    ada: User,
    bob: User,
    settings: Settings,
    session: Session,
) -> None:
    source = make_source(session, "Kept")
    subscribe(session, ada, source)
    subscribe(session, bob, source)
    before = source_row(test_db, source.id)

    response = client.delete(f"{URL}/{source.id}", headers=bearer(ada, settings))

    assert response.status_code == 204
    assert response.content == b""
    assert follow_rows(test_db) == [(bob.id, source.id)]
    after = source_row(test_db, source.id)
    assert after == before  # including is_active and the row version (no UPDATE)
    assert after["is_active"] is True
    catalog = client.get(f"/api/v1/sources/{source.id}", headers=bearer(ada, settings))
    assert catalog.status_code == 200
    assert catalog.json()["data"]["is_followed"] is False


def test_unfollow_when_not_following_returns_404(
    client: TestClient, ada: User, settings: Settings, session: Session
) -> None:
    source = make_source(session, "Never followed")

    for source_id in (source.id, source.id + 1_000_000):
        response = client.delete(f"{URL}/{source_id}", headers=bearer(ada, settings))
        assert response.status_code == 404
        assert response.json() == {
            "error": {
                "code": "NOT_FOLLOWING",
                "message": "You do not follow this source.",
            }
        }


def test_unfollow_then_follow_again(
    client: TestClient,
    test_db: Connection,
    ada: User,
    settings: Settings,
    session: Session,
) -> None:
    source = make_source(session, "Again")
    headers = bearer(ada, settings)

    assert client.post(f"{URL}/{source.id}", headers=headers).status_code == 201
    assert client.delete(f"{URL}/{source.id}", headers=headers).status_code == 204
    assert client.delete(f"{URL}/{source.id}", headers=headers).status_code == 404
    assert client.post(f"{URL}/{source.id}", headers=headers).status_code == 201
    assert follow_rows(test_db, ada) == [(ada.id, source.id)]


def test_inactive_followed_source_can_still_be_unfollowed(
    client: TestClient,
    test_db: Connection,
    ada: User,
    settings: Settings,
    session: Session,
) -> None:
    source = make_source(session, "Retired", is_active=False)
    subscribe(session, ada, source)

    assert (
        client.delete(f"{URL}/{source.id}", headers=bearer(ada, settings)).status_code
        == 204
    )
    assert follow_rows(test_db, ada) == []
    assert source_row(test_db, source.id)["is_active"] is False


# --- Listing ---------------------------------------------------------------------------------------


def test_listing_includes_inactive_sources_and_followed_at(
    client: TestClient, ada: User, settings: Settings, session: Session
) -> None:
    base = datetime(2026, 1, 1, tzinfo=UTC)
    active = make_source(session, "Active")
    retired = make_source(session, "Retired", is_active=False)
    subscribe(session, ada, active, at=base)
    subscribe(session, ada, retired, at=base + timedelta(hours=1))

    response = client.get(URL, headers=bearer(ada, settings))

    items = response.json()["data"]["items"]
    assert [(item["id"], item["is_active"]) for item in items] == [
        (retired.id, False),
        (active.id, True),
    ]
    assert [datetime.fromisoformat(item["followed_at"]) for item in items] == [
        base + timedelta(hours=1),
        base,
    ]
    assert all(item["followed_at"].endswith(("Z", "+00:00")) for item in items)
    assert "internal-etag" not in response.text


def test_listing_order_breaks_ties_by_subscription_id(
    client: TestClient, ada: User, settings: Settings, session: Session
) -> None:
    same_time = datetime(2026, 1, 1, tzinfo=UTC)
    sources = [make_source(session, f"Tie {n}") for n in range(3)]
    for source in sources:
        subscribe(session, ada, source, at=same_time)

    items = client.get(URL, headers=bearer(ada, settings)).json()["data"]["items"]

    assert [item["id"] for item in items] == [s.id for s in reversed(sources)]


def test_pagination_total_and_stable_pages(
    client: TestClient, ada: User, bob: User, settings: Settings, session: Session
) -> None:
    base = datetime(2026, 1, 1, tzinfo=UTC)
    for number in range(25):
        subscribe(
            session,
            ada,
            make_source(session, f"S{number:02d}"),
            at=base + timedelta(minutes=number % 4),
        )
    subscribe(session, bob, make_source(session, "Bob's"))
    headers = bearer(ada, settings)

    default = client.get(URL, headers=headers).json()["data"]
    everything = client.get(URL, params={"limit": 100}, headers=headers).json()["data"]
    paged: list[int] = []
    for offset in range(0, 25, 7):
        page = client.get(URL, params={"limit": 7, "offset": offset}, headers=headers)
        paged.extend(item["id"] for item in page.json()["data"]["items"])
    beyond = client.get(URL, params={"limit": 5, "offset": 40}, headers=headers).json()[
        "data"
    ]

    assert (default["limit"], default["offset"], default["total"]) == (20, 0, 25)
    assert len(default["items"]) == 20
    assert everything["total"] == 25  # Bob's subscription is not counted
    assert paged == [item["id"] for item in everything["items"]]
    assert len(set(paged)) == 25
    assert beyond == {"items": [], "total": 25, "limit": 5, "offset": 40}
    followed = [datetime.fromisoformat(i["followed_at"]) for i in everything["items"]]
    assert followed == sorted(followed, reverse=True)


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 101}, {"offset": -1}])
def test_invalid_pagination_returns_422(
    client: TestClient, ada: User, settings: Settings, params: dict[str, int]
) -> None:
    response = client.get(URL, params=params, headers=bearer(ada, settings))

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


def test_empty_listing(client: TestClient, ada: User, settings: Settings) -> None:
    assert client.get(URL, headers=bearer(ada, settings)).json() == {
        "data": {"items": [], "total": 0, "limit": 20, "offset": 0}
    }


def test_authentication_is_required(client: TestClient, session: Session) -> None:
    source = make_source(session, "Any")

    for method, url in (
        ("get", URL),
        ("post", f"{URL}/{source.id}"),
        ("delete", f"{URL}/{source.id}"),
    ):
        response = getattr(client, method)(url)
        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"


# --- Efficiency -------------------------------------------------------------------------------------


def test_listing_uses_a_constant_number_of_queries(
    client: TestClient,
    test_db: Connection,
    ada: User,
    settings: Settings,
    session: Session,
) -> None:
    headers = bearer(ada, settings)
    for number in range(3):
        subscribe(session, ada, make_source(session, f"Small {number}"))
    session.expire_all()
    small = len(statements_during(test_db, lambda: client.get(URL, headers=headers)))

    for number in range(30):
        subscribe(session, ada, make_source(session, f"Large {number:02d}"))
    session.expire_all()
    large = len(
        statements_during(
            test_db, lambda: client.get(URL, params={"limit": 100}, headers=headers)
        )
    )

    # Authentication lookup + one page query + one count query, regardless of size.
    assert small == large == 3
