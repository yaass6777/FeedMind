"""Source catalog endpoints against real PostgreSQL (opt-in, feedmind_test only).

Every source, user and follow is created inside the fixture's always-rolled-back
transaction. Any sources already present in feedmind_test are deactivated first
(also rolled back), so each test controls the catalog completely and does not
depend on seed data.
"""

from collections.abc import Iterator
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

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("isolated_env")]

URL = "/api/v1/sources"
_sequence = count(1)


@pytest.fixture
def settings() -> Settings:
    return app_settings()


@pytest.fixture
def session(test_db: Connection) -> Iterator[Session]:
    # Start every test from an empty catalog (rolled back with everything else).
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
    session.flush()
    return user


def make_source(
    session: Session, name: str, *, category_id: int = 1, is_active: bool = True
) -> Source:
    token = next(_sequence)
    source = Source(
        name=name,
        feed_url=f"https://feeds.example.com/{token}/rss",
        website_url=f"https://example.com/{token}",
        description=f"Description of {name}",
        category_id=category_id,
        is_active=is_active,
        etag='W/"internal-etag"',
        last_modified="Wed, 21 Oct 2015 07:28:00 GMT",
    )
    session.add(source)
    session.flush()
    return source


def follow(session: Session, user: User, source: Source) -> None:
    session.add(UserSource(user_id=user.id, source_id=source.id))
    session.flush()


@pytest.fixture
def reader(session: Session) -> User:
    return make_user(session)


@pytest.fixture
def auth(reader: User, settings: Settings) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {create_access_token(reader.id, settings=settings)}"
    }


def names(response: Any) -> list[str]:
    return [item["name"] for item in response.json()["data"]["items"]]


# --- Listing --------------------------------------------------------------------------------


def test_authenticated_listing_returns_active_sources(
    client: TestClient, session: Session, auth: dict[str, str]
) -> None:
    source = make_source(session, "Ars Technica", category_id=1)

    response = client.get(URL, headers=auth)

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["total"] == 1
    assert data["items"] == [
        {
            "id": source.id,
            "name": "Ars Technica",
            "feed_url": source.feed_url,
            "website_url": source.website_url,
            "description": "Description of Ars Technica",
            "category": {"id": 1, "name": "Technology", "slug": "technology"},
            "is_followed": False,
        }
    ]
    assert "internal-etag" not in response.text
    assert "2015" not in response.text


def test_unauthenticated_requests_are_rejected(
    client: TestClient, session: Session
) -> None:
    source = make_source(session, "Anything")

    for url in (URL, f"{URL}/{source.id}"):
        response = client.get(url)
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "UNAUTHORIZED"
        assert response.headers["www-authenticate"] == "Bearer"


def test_inactive_sources_are_excluded_from_listing_and_total(
    client: TestClient, session: Session, auth: dict[str, str]
) -> None:
    make_source(session, "Active One")
    make_source(session, "Dormant", is_active=False)
    make_source(session, "Active Two")

    data = client.get(URL, headers=auth).json()["data"]

    assert [item["name"] for item in data["items"]] == ["Active One", "Active Two"]
    assert data["total"] == 2


def test_empty_catalog(client: TestClient, auth: dict[str, str]) -> None:
    response = client.get(URL, headers=auth)

    assert response.status_code == 200
    assert response.json() == {
        "data": {"items": [], "total": 0, "limit": 20, "offset": 0}
    }


def test_catalog_with_only_inactive_sources_is_empty(
    client: TestClient, session: Session, auth: dict[str, str]
) -> None:
    make_source(session, "Dormant", is_active=False)

    assert client.get(URL, headers=auth).json()["data"]["total"] == 0


# --- Pagination and ordering ---------------------------------------------------------------------


def test_default_pagination_returns_twenty_and_full_total(
    client: TestClient, session: Session, auth: dict[str, str]
) -> None:
    for number in range(25):
        make_source(session, f"Source {number:02d}")

    data = client.get(URL, headers=auth).json()["data"]

    assert (data["limit"], data["offset"], data["total"]) == (20, 0, 25)
    assert len(data["items"]) == 20
    assert data["items"][0]["name"] == "Source 00"
    assert data["items"][-1]["name"] == "Source 19"


def test_custom_limit_and_offset(
    client: TestClient, session: Session, auth: dict[str, str]
) -> None:
    for number in range(12):
        make_source(session, f"Source {number:02d}")

    response = client.get(URL, params={"limit": 5, "offset": 5}, headers=auth)

    data = response.json()["data"]
    assert names(response) == [f"Source {n:02d}" for n in range(5, 10)]
    assert (data["limit"], data["offset"], data["total"]) == (5, 5, 12)


def test_last_partial_page_and_offset_past_the_end(
    client: TestClient, session: Session, auth: dict[str, str]
) -> None:
    for number in range(7):
        make_source(session, f"Source {number:02d}")

    last = client.get(URL, params={"limit": 5, "offset": 5}, headers=auth)
    beyond = client.get(URL, params={"limit": 5, "offset": 50}, headers=auth)

    assert names(last) == ["Source 05", "Source 06"]
    assert beyond.json()["data"] == {"items": [], "total": 7, "limit": 5, "offset": 50}


@pytest.mark.parametrize(
    "params",
    [{"limit": 0}, {"limit": 101}, {"offset": -1}],
)
def test_invalid_pagination_returns_422(
    client: TestClient, auth: dict[str, str], params: dict[str, int]
) -> None:
    response = client.get(URL, params=params, headers=auth)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


def test_ordering_is_by_name_then_id(
    client: TestClient, session: Session, auth: dict[str, str]
) -> None:
    later = make_source(session, "Charlie")
    first_twin = make_source(session, "Bravo")
    second_twin = make_source(session, "Bravo")
    make_source(session, "Alpha")

    items = client.get(URL, headers=auth).json()["data"]["items"]

    assert [item["name"] for item in items] == ["Alpha", "Bravo", "Bravo", "Charlie"]
    assert [items[1]["id"], items[2]["id"]] == [first_twin.id, second_twin.id]
    assert first_twin.id < second_twin.id
    assert items[3]["id"] == later.id


def test_pages_partition_the_catalog_without_gaps_or_duplicates(
    client: TestClient, session: Session, auth: dict[str, str]
) -> None:
    for number in range(11):
        make_source(session, "Same Name" if number % 2 else f"Name {number:02d}")

    everything = client.get(URL, params={"limit": 100}, headers=auth).json()["data"]
    paged = []
    for offset in range(0, 11, 3):
        page = client.get(URL, params={"limit": 3, "offset": offset}, headers=auth)
        paged.extend(item["id"] for item in page.json()["data"]["items"])

    assert paged == [item["id"] for item in everything["items"]]
    assert len(set(paged)) == 11


# --- Detail ------------------------------------------------------------------------------------------


def test_authenticated_detail(
    client: TestClient, session: Session, auth: dict[str, str]
) -> None:
    source = make_source(session, "Science Daily", category_id=5)

    response = client.get(f"{URL}/{source.id}", headers=auth)

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["id"] == source.id
    assert data["category"] == {"id": 5, "name": "Science", "slug": "science"}
    assert data["is_followed"] is False
    assert "internal-etag" not in response.text


def test_inactive_source_detail_is_404(
    client: TestClient, session: Session, auth: dict[str, str]
) -> None:
    source = make_source(session, "Dormant", is_active=False)

    response = client.get(f"{URL}/{source.id}", headers=auth)

    assert response.status_code == 404
    assert response.json() == {
        "error": {
            "code": "SOURCE_NOT_FOUND",
            "message": "The requested source does not exist.",
        }
    }


def test_nonexistent_source_detail_is_404(
    client: TestClient, session: Session, auth: dict[str, str]
) -> None:
    source = make_source(session, "Exists")

    for missing in (source.id + 1_000_000, 2**63 - 1):
        response = client.get(f"{URL}/{missing}", headers=auth)
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "SOURCE_NOT_FOUND"


# --- is_followed ----------------------------------------------------------------------------------------


def test_is_followed_reflects_the_current_users_follows(
    client: TestClient, session: Session, reader: User, auth: dict[str, str]
) -> None:
    followed = make_source(session, "Followed")
    not_followed = make_source(session, "Not Followed")
    follow(session, reader, followed)

    items = client.get(URL, headers=auth).json()["data"]["items"]
    state = {item["id"]: item["is_followed"] for item in items}

    assert state == {followed.id: True, not_followed.id: False}
    assert client.get(f"{URL}/{followed.id}", headers=auth).json()["data"][
        "is_followed"
    ]
    assert not client.get(f"{URL}/{not_followed.id}", headers=auth).json()["data"][
        "is_followed"
    ]


def test_another_users_follows_do_not_leak(
    client: TestClient,
    session: Session,
    reader: User,
    auth: dict[str, str],
    settings: Settings,
) -> None:
    source = make_source(session, "Popular")
    other = make_user(session)
    follow(session, other, source)
    other_auth = {
        "Authorization": f"Bearer {create_access_token(other.id, settings=settings)}"
    }

    mine = client.get(URL, headers=auth).json()["data"]["items"]
    theirs = client.get(URL, headers=other_auth).json()["data"]["items"]

    assert [item["is_followed"] for item in mine] == [False]
    assert [item["is_followed"] for item in theirs] == [True]
    assert (
        client.get(f"{URL}/{source.id}", headers=auth).json()["data"]["is_followed"]
        is False
    )


def test_follows_do_not_duplicate_catalog_rows(
    client: TestClient, session: Session, reader: User, auth: dict[str, str]
) -> None:
    source = make_source(session, "Shared")
    follow(session, reader, source)
    for _ in range(3):
        follow(session, make_user(session), source)

    data = client.get(URL, headers=auth).json()["data"]

    assert data["total"] == 1
    assert [item["id"] for item in data["items"]] == [source.id]


# --- Efficiency and read-only behaviour --------------------------------------------------------------------


def test_listing_uses_a_constant_number_of_queries(
    client: TestClient,
    session: Session,
    test_db: Connection,
    reader: User,
    auth: dict[str, str],
) -> None:
    for number in range(3):
        follow(session, reader, make_source(session, f"Small {number}"))
    small = len(statements_during(test_db, lambda: client.get(URL, headers=auth)))

    for number in range(30):
        follow(session, reader, make_source(session, f"Large {number:02d}"))
    session.expire_all()
    large = len(
        statements_during(
            test_db, lambda: client.get(URL, params={"limit": 100}, headers=auth)
        )
    )

    # Authentication lookup + one page query + one count query, regardless of size.
    assert small == large == 3


def test_detail_uses_two_queries(
    client: TestClient, session: Session, test_db: Connection, auth: dict[str, str]
) -> None:
    detail_url = f"{URL}/{make_source(session, 'One').id}"  # read the id up front
    session.expire_all()

    assert (
        len(statements_during(test_db, lambda: client.get(detail_url, headers=auth)))
        == 2
    )  # authentication lookup + detail query


def test_catalog_requests_change_no_rows(
    client: TestClient, session: Session, test_db: Connection, auth: dict[str, str]
) -> None:
    source = make_source(session, "Stable")
    query = text("SELECT sources.*, xmin::text AS version FROM sources WHERE id = :id")
    before = dict(test_db.execute(query, {"id": source.id}).mappings().one())
    follows_before = test_db.execute(text("SELECT count(*) FROM user_sources")).scalar()

    client.get(URL, headers=auth)
    client.get(f"{URL}/{source.id}", headers=auth)

    assert dict(test_db.execute(query, {"id": source.id}).mappings().one()) == before
    assert test_db.execute(text("SELECT count(*) FROM user_sources")).scalar() == (
        follows_before
    )
