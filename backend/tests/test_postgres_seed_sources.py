"""Curated source seed data on real PostgreSQL (feedmind_test only; opt-in).

State tests read the committed seed rows (feedmind_test is migrated to head).
Migration tests run Alembic on the test's own connection inside a transaction
that is always rolled back, so nothing they do persists. Identity sequences are
not transactional: re-upgrades consume new source IDs, which is harmless because
nothing depends on specific source IDs.

The API tests at the end exercise the Stage 2B/2C endpoints against the real
seeded rows (not deactivated), proving the seed data is compatible with them.
"""

import importlib.util
from collections import Counter
from collections.abc import Iterator
from itertools import count
from types import ModuleType
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from conftest import BACKEND_DIR, api_client
from fastapi.testclient import TestClient
from sqlalchemy import Connection, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.core import config
from app.core.config import Settings
from app.core.security import create_access_token
from app.models import User

pytestmark = pytest.mark.integration

SEED_CATEGORIES_REVISION = "61c116438233"
SEED_SOURCES_REVISION = "293e82362418"
WORKER_COLUMNS = ("last_attempted_at", "last_successful_at", "etag", "last_modified")
_sequence = count(1)


def load_migration() -> ModuleType:
    (path,) = (BACKEND_DIR / "migrations" / "versions").glob(
        f"*{SEED_SOURCES_REVISION}_seed_initial_sources.py"
    )
    spec = importlib.util.spec_from_file_location("seed_sources", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MIGRATION = load_migration()
SEEDS = list(MIGRATION.SEED_SOURCES)
SEED_URLS = [str(seed["feed_url"]) for seed in SEEDS]


@pytest.fixture
def alembic_on(test_db: Connection) -> Config:
    """Alembic config that runs migrations on the rolled-back test connection."""
    alembic_config = Config(str(BACKEND_DIR / "alembic.ini"))
    alembic_config.attributes["connection"] = test_db
    alembic_config.attributes["configure_logger"] = False
    return alembic_config


def current_revision(connection: Connection) -> str | None:
    return MigrationContext.configure(connection).get_current_revision()


def seeded_rows(connection: Connection) -> list[dict[str, Any]]:
    result = connection.execute(
        text(
            "SELECT s.*, c.slug AS category_slug FROM sources s "
            "JOIN categories c ON c.id = s.category_id "
            "WHERE s.feed_url = ANY(:urls) ORDER BY s.id"
        ),
        {"urls": SEED_URLS},
    ).mappings()
    return [dict(row) for row in result]


def all_feed_urls(connection: Connection) -> set[str]:
    return {row[0] for row in connection.execute(text("SELECT feed_url FROM sources"))}


def insert_source(
    connection: Connection, feed_url: str, name: str = "Unrelated"
) -> int:
    return connection.execute(
        text(
            "INSERT INTO sources (name, feed_url, category_id) VALUES "
            "(:name, :url, (SELECT id FROM categories WHERE slug = 'technology')) "
            "RETURNING id"
        ),
        {"name": name, "url": feed_url},
    ).scalar_one()


def insert_user(connection: Connection) -> int:
    token = next(_sequence)
    return connection.execute(
        text(
            "INSERT INTO users (name, email, password_hash) "
            "VALUES ('U', :email, 'x') RETURNING id"
        ),
        {"email": f"seed-sources-{token}@example.com"},
    ).scalar_one()


def seeded_source_id(connection: Connection, index: int = 0) -> int:
    return connection.execute(
        text("SELECT id FROM sources WHERE feed_url = :url"), {"url": SEED_URLS[index]}
    ).scalar_one()


# --- Seeded state -----------------------------------------------------------------------


def test_database_is_at_the_source_seed_revision(test_db: Connection) -> None:
    assert test_db.execute(text("SELECT current_database()")).scalar() == (
        "feedmind_test"
    )
    assert current_revision(test_db) == SEED_SOURCES_REVISION


def test_exactly_the_24_approved_sources_are_seeded(test_db: Connection) -> None:
    rows = seeded_rows(test_db)

    assert len(rows) == 24
    by_url = {row["feed_url"]: row for row in rows}
    for seed in SEEDS:
        row = by_url[seed["feed_url"]]
        assert row["name"] == seed["name"]
        assert row["website_url"] == seed["website_url"]
        assert row["description"] == seed["description"]
        assert row["is_active"] is True


def test_three_sources_per_category_with_correct_foreign_keys(
    test_db: Connection,
) -> None:
    rows = seeded_rows(test_db)
    by_url = {row["feed_url"]: row for row in rows}

    for seed in SEEDS:
        assert by_url[seed["feed_url"]]["category_slug"] == seed["category_slug"]
    counts = Counter(row["category_slug"] for row in rows)
    assert len(counts) == 8
    assert set(counts.values()) == {3}


def test_ids_and_timestamps_are_generated(test_db: Connection) -> None:
    rows = seeded_rows(test_db)

    ids = [row["id"] for row in rows]
    assert all(isinstance(source_id, int) and source_id > 0 for source_id in ids)
    assert len(set(ids)) == 24
    for row in rows:
        assert row["created_at"] is not None
        assert row["created_at"].tzinfo is not None


def test_worker_bookkeeping_fields_are_null(test_db: Connection) -> None:
    for row in seeded_rows(test_db):
        for column in WORKER_COLUMNS:
            assert row[column] is None, (row["name"], column)


def test_google_finance_was_not_inserted(test_db: Connection) -> None:
    rows = test_db.execute(
        text(
            "SELECT count(*) FROM sources WHERE name ILIKE '%google finance%' "
            "OR feed_url LIKE '%google.com/finance%' "
            "OR website_url LIKE '%google.com/finance%'"
        )
    ).scalar()

    assert rows == 0


# --- Upgrade conflict policy (rolled back) ------------------------------------------------


def test_upgrade_refuses_an_existing_seed_feed_url(
    test_db: Connection, alembic_on: Config
) -> None:
    command.downgrade(alembic_on, SEED_CATEGORIES_REVISION)
    existing_id = insert_source(test_db, SEED_URLS[5], name="Manually added")

    with (
        pytest.raises(
            RuntimeError, match=r"Cannot seed sources: 1 existing source row"
        ) as excinfo,
        test_db.begin_nested(),
    ):
        command.upgrade(alembic_on, SEED_SOURCES_REVISION)

    assert SEED_URLS[5] in str(excinfo.value)
    # Nothing inserted, nothing overwritten, revision not advanced.
    rows = test_db.execute(text("SELECT id, name, feed_url FROM sources")).all()
    assert [tuple(row) for row in rows] == [
        (existing_id, "Manually added", SEED_URLS[5])
    ]
    assert current_revision(test_db) == SEED_CATEGORIES_REVISION


def test_upgrade_refuses_missing_category_slugs(
    test_db: Connection, alembic_on: Config
) -> None:
    command.downgrade(alembic_on, SEED_CATEGORIES_REVISION)
    test_db.execute(text("UPDATE categories SET slug = 'sport' WHERE slug = 'sports'"))

    with (
        pytest.raises(RuntimeError, match=r"missing category slug\(s\) sports"),
        test_db.begin_nested(),
    ):
        command.upgrade(alembic_on, SEED_SOURCES_REVISION)

    assert test_db.execute(text("SELECT count(*) FROM sources")).scalar() == 0
    assert current_revision(test_db) == SEED_CATEGORIES_REVISION


def test_unique_constraint_remains_the_final_guard(
    test_db: Connection, alembic_on: Config
) -> None:
    """Even without the pre-check, PostgreSQL rejects a duplicate seed URL."""
    command.downgrade(alembic_on, SEED_CATEGORIES_REVISION)
    insert_source(test_db, SEED_URLS[0])
    statement = MIGRATION.sources.insert().values(
        name="Twin",
        feed_url=SEED_URLS[0],
        category_id=MIGRATION._category_id("technology"),
        is_active=True,
    )

    with pytest.raises(DBAPIError) as excinfo, test_db.begin_nested():
        test_db.execute(statement)

    assert excinfo.value.orig.diag.constraint_name == "uq_sources_feed_url"


@pytest.mark.parametrize(
    "equivalent",
    [
        "HTTPS://TechCrunch.COM/feed/",  # scheme and host case
        "https://WWW.LiveMint.com/rss/markets",  # host case only
        "Https://news.google.COM/rss?hl=en-IN&gl=IN&ceid=IN:en",  # with a query
    ],
)
def test_upgrade_refuses_a_normalized_equivalent_existing_url(
    test_db: Connection, alembic_on: Config, equivalent: str
) -> None:
    """The exact-string unique constraint would let these in; the pre-check not."""
    command.downgrade(alembic_on, SEED_CATEGORIES_REVISION)
    existing_id = insert_source(test_db, equivalent, name="Case variant")

    with (
        pytest.raises(
            RuntimeError, match=r"Cannot seed sources: 1 existing source row"
        ) as excinfo,
        test_db.begin_nested(),
    ):
        command.upgrade(alembic_on, SEED_SOURCES_REVISION)

    assert equivalent in str(excinfo.value)
    assert "scheme/hostname case" in str(excinfo.value)
    rows = test_db.execute(text("SELECT id, feed_url FROM sources")).all()
    assert [tuple(row) for row in rows] == [(existing_id, equivalent)]
    assert current_revision(test_db) == SEED_CATEGORIES_REVISION


def test_upgrade_ignores_urls_that_differ_beyond_scheme_and_host_case(
    test_db: Connection, alembic_on: Config
) -> None:
    """Path case, query case and trailing slashes are significant: no conflict."""
    command.downgrade(alembic_on, SEED_CATEGORIES_REVISION)
    unrelated = {
        "https://techcrunch.com/FEED/",  # path case
        "https://techcrunch.com/feed",  # no trailing slash
        "https://www.livemint.com/rss/Markets",  # path case
        "https://news.google.com/rss?hl=en-in&gl=in&ceid=in:en",  # query case
        "https://unrelated.example.com/rss",
    }
    for index, url in enumerate(sorted(unrelated)):
        insert_source(test_db, url, name=f"Unrelated {index}")

    command.upgrade(alembic_on, SEED_SOURCES_REVISION)

    assert len(seeded_rows(test_db)) == 24
    assert all_feed_urls(test_db) == set(SEED_URLS) | unrelated
    assert current_revision(test_db) == SEED_SOURCES_REVISION


# --- Downgrade safety (rolled back) ----------------------------------------------------------


def test_downgrade_removes_only_the_seeded_rows(
    test_db: Connection, alembic_on: Config
) -> None:
    unrelated = {
        "https://unrelated.example.com/rss",
        "https://techcrunch.com/feed",  # near-twin of a seed URL (no trailing slash)
    }
    for url in unrelated:
        insert_source(test_db, url, name=f"Keep {url}")

    command.downgrade(alembic_on, SEED_CATEGORIES_REVISION)

    assert all_feed_urls(test_db) == unrelated
    assert current_revision(test_db) == SEED_CATEGORIES_REVISION


@pytest.mark.parametrize(
    "reference", ["user_sources", "article_sources", "source_fetch_logs"]
)
def test_downgrade_refuses_while_a_seeded_source_is_referenced(
    test_db: Connection, alembic_on: Config, reference: str
) -> None:
    source_id = seeded_source_id(test_db, 7)
    if reference == "user_sources":
        test_db.execute(
            text("INSERT INTO user_sources (user_id, source_id) VALUES (:u, :s)"),
            {"u": insert_user(test_db), "s": source_id},
        )
    elif reference == "article_sources":
        article_id = test_db.execute(
            text(
                "INSERT INTO articles (canonical_url, original_url, title) VALUES "
                "('https://a.example.com/x', 'https://a.example.com/x', 'A') RETURNING id"
            )
        ).scalar_one()
        test_db.execute(
            text("INSERT INTO article_sources (article_id, source_id) VALUES (:a, :s)"),
            {"a": article_id, "s": source_id},
        )
    else:
        test_db.execute(
            text(
                "INSERT INTO source_fetch_logs (source_id, status) "
                "VALUES (:s, 'SUCCESS')"
            ),
            {"s": source_id},
        )

    with (
        pytest.raises(
            RuntimeError, match=rf"Cannot remove seed sources.*{reference}: 1"
        ),
        test_db.begin_nested(),
    ):
        command.downgrade(alembic_on, SEED_CATEGORIES_REVISION)

    # Nothing was deleted: no follows were cascaded away, all 24 sources remain.
    assert len(seeded_rows(test_db)) == 24
    assert test_db.execute(text(f"SELECT count(*) FROM {reference}")).scalar() == 1
    assert current_revision(test_db) == SEED_SOURCES_REVISION


@pytest.mark.parametrize("reference", ["user_sources", "source_fetch_logs"])
def test_offline_guard_aborts_the_sql_script_when_referenced(
    test_db: Connection, reference: str
) -> None:
    """The guard emitted for ``--sql`` downgrades really raises in PostgreSQL."""
    source_id = seeded_source_id(test_db, 3)
    if reference == "user_sources":
        test_db.execute(
            text("INSERT INTO user_sources (user_id, source_id) VALUES (:u, :s)"),
            {"u": insert_user(test_db), "s": source_id},
        )
    else:
        test_db.execute(
            text(
                "INSERT INTO source_fetch_logs (source_id, status) VALUES (:s, 'FAILED')"
            ),
            {"s": source_id},
        )
    guard = MIGRATION._offline_reference_guard()

    with (
        pytest.raises(DBAPIError, match="Cannot remove seed sources"),
        test_db.begin_nested(),
    ):
        test_db.exec_driver_sql(guard)


def test_offline_guard_passes_when_nothing_is_referenced(test_db: Connection) -> None:
    with test_db.begin_nested():
        test_db.exec_driver_sql(MIGRATION._offline_reference_guard())  # no error


def test_upgrade_downgrade_reupgrade_round_trip(
    test_db: Connection, alembic_on: Config
) -> None:
    keep = insert_source(test_db, "https://round-trip.example.com/rss")
    old_ids = {row["id"] for row in seeded_rows(test_db)}

    command.downgrade(alembic_on, SEED_CATEGORIES_REVISION)
    assert seeded_rows(test_db) == []
    assert current_revision(test_db) == SEED_CATEGORIES_REVISION

    command.upgrade(alembic_on, "head")

    rows = seeded_rows(test_db)
    assert len(rows) == 24
    assert current_revision(test_db) == SEED_SOURCES_REVISION
    assert {row["id"] for row in rows}.isdisjoint(old_ids)  # freshly generated
    assert all(row["is_active"] for row in rows)
    assert (
        test_db.execute(
            text("SELECT count(*) FROM sources WHERE id = :id"), {"id": keep}
        ).scalar()
        == 1
    )


# --- Compatibility with the Stage 2B/2C APIs -------------------------------------------------


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[Settings]:
    for name in ("APP_NAME", "APP_ENV", "DEBUG", "ACCESS_TOKEN_EXPIRE_MINUTES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    config.get_settings.cache_clear()
    yield Settings(
        secret_key="a" * 40,
        database_url="postgresql+psycopg://user:pass@localhost:5432/feedmind_test",
        cors_origins="http://localhost:5173",
    )
    config.get_settings.cache_clear()


@pytest.fixture
def client(session: Session, settings: Settings) -> TestClient:
    return api_client(session, settings)


@pytest.fixture
def auth(session: Session, settings: Settings) -> dict[str, str]:
    user = User(
        name="Seed Reader",
        email=f"seed-reader-{next(_sequence)}@example.com",
        password_hash="not-a-real-hash",
    )
    session.add(user)
    session.commit()  # releases the SAVEPOINT only; the test transaction rolls back
    return {
        "Authorization": f"Bearer {create_access_token(user.id, settings=settings)}"
    }


def test_catalog_lists_all_seeded_sources_in_name_order(
    client: TestClient, test_db: Connection, auth: dict[str, str]
) -> None:
    everything = client.get("/api/v1/sources", params={"limit": 100}, headers=auth)
    first_page = client.get("/api/v1/sources", headers=auth).json()["data"]

    assert everything.status_code == 200
    data = everything.json()["data"]
    assert data["total"] == 24
    expected = [
        row[0]
        for row in test_db.execute(
            text("SELECT name FROM sources WHERE is_active ORDER BY name, id")
        )
    ]
    assert [item["name"] for item in data["items"]] == expected
    assert (len(first_page["items"]), first_page["total"]) == (20, 24)
    for item in data["items"]:
        assert item["is_followed"] is False
        assert set(item["category"]) == {"id", "name", "slug"}
    assert "etag" not in everything.text and "last_modified" not in everything.text


def test_every_seeded_source_has_a_working_detail_endpoint(
    client: TestClient, test_db: Connection, auth: dict[str, str]
) -> None:
    for row in seeded_rows(test_db):
        response = client.get(f"/api/v1/sources/{row['id']}", headers=auth)

        assert response.status_code == 200, row["name"]
        data = response.json()["data"]
        assert data["name"] == row["name"]
        assert data["feed_url"] == row["feed_url"]
        assert data["website_url"] == row["website_url"]
        assert data["description"] == row["description"]
        assert data["category"]["slug"] == row["category_slug"]


def test_seeded_sources_can_be_followed_listed_and_unfollowed(
    client: TestClient, test_db: Connection, auth: dict[str, str]
) -> None:
    rows = seeded_rows(test_db)
    chosen = [rows[0], rows[11], rows[23]]

    for row in chosen:
        assert (
            client.post(
                f"/api/v1/users/me/sources/{row['id']}", headers=auth
            ).status_code
            == 201
        )
    listed = client.get("/api/v1/users/me/sources", headers=auth).json()["data"]
    duplicate = client.post(f"/api/v1/users/me/sources/{chosen[0]['id']}", headers=auth)
    unfollow = client.delete(
        f"/api/v1/users/me/sources/{chosen[0]['id']}", headers=auth
    )
    after = client.get("/api/v1/users/me/sources", headers=auth).json()["data"]

    assert listed["total"] == 3
    assert {item["id"] for item in listed["items"]} == {row["id"] for row in chosen}
    assert all(item["is_active"] is True for item in listed["items"])
    assert duplicate.status_code == 409
    assert unfollow.status_code == 204
    assert after["total"] == 2
    assert len(seeded_rows(test_db)) == 24  # unfollow never deletes a source
