"""Article repository against real PostgreSQL (opt-in, feedmind_test only).

Everything runs inside the ``test_db`` fixture's always-rolled-back transaction,
through a session joined to it with a SAVEPOINT. Nothing is committed: the
repositories under test must not commit either, and one test proves it.

A statement that fails inside PostgreSQL aborts the surrounding transaction, so
expected failures are wrapped in ``session.begin_nested()`` (a SAVEPOINT that is
rolled back), which keeps the test's other rows usable.
"""

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from itertools import count

import pytest
from sqlalchemy import Connection, event, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.errors import is_unique_violation
from app.models import Article, ArticleCategory, ArticleSource, Category, Source
from app.repositories import article as article_repository
from app.repositories.article import SourceLinkOutcome

pytestmark = pytest.mark.integration

_sequence = count(1)


@pytest.fixture
def session(test_db: Connection) -> Iterator[Session]:
    # autoflush=False, like the application's own session factory.
    with Session(
        bind=test_db, autoflush=False, join_transaction_mode="create_savepoint"
    ) as session:
        yield session


@pytest.fixture
def statements(test_db: Connection) -> Iterator[list[str]]:
    """Every SQL statement sent on the test connection, in order."""
    sent: list[str] = []

    def record(conn, cursor, statement, parameters, context, executemany) -> None:
        sent.append(statement)

    event.listen(test_db, "before_cursor_execute", record)
    yield sent
    event.remove(test_db, "before_cursor_execute", record)


def make_source(session: Session) -> Source:
    token = next(_sequence)
    source = Source(
        name=f"Source {token}",
        feed_url=f"https://feeds.example.com/{token}/rss",
        category_id=1,
    )
    session.add(source)
    session.flush()
    return source


def make_article(session: Session, **overrides: object) -> Article:
    token = next(_sequence)
    values: dict[str, object] = {
        "canonical_url": f"https://news.example.com/story-{token}",
        "original_url": f"https://news.example.com/story-{token}?utm_source=x",
        "title": f"Story {token}",
    }
    values.update(overrides)
    article = Article(**values)
    session.add(article)
    session.flush()
    return article


def category_ids(session: Session, how_many: int) -> list[int]:
    ids = list(session.scalars(select(Category.id).order_by(Category.id)))
    assert len(ids) >= how_many, "feedmind_test has no seeded categories"
    return ids[:how_many]


def article_count(session: Session) -> int:
    return session.scalar(select(func.count()).select_from(Article))


def mapping_count(session: Session, **filters: object) -> int:
    statement = select(func.count()).select_from(ArticleSource)
    for column, value in filters.items():
        statement = statement.where(getattr(ArticleSource, column) == value)
    return session.scalar(statement)


# --- get_by_canonical_urls --------------------------------------------------------------


def test_batch_lookup_returns_existing_articles_keyed_by_url(session: Session) -> None:
    first, second, _unrelated = (make_article(session) for _ in range(3))

    found = article_repository.get_by_canonical_urls(
        session,
        canonical_urls=[
            first.canonical_url,
            "https://news.example.com/never-stored",
            second.canonical_url,
            first.canonical_url,  # duplicates are harmless
        ],
    )

    assert found == {first.canonical_url: first, second.canonical_url: second}


def test_batch_lookup_is_exact_and_case_sensitive(session: Session) -> None:
    article = make_article(session, canonical_url="https://news.example.com/Path")

    found = article_repository.get_by_canonical_urls(
        session,
        canonical_urls=[
            "https://news.example.com/path",
            "https://news.example.com/Path/",
            article.canonical_url,
        ],
    )

    assert list(found) == [article.canonical_url]


def test_batch_lookup_of_nothing_sends_no_query(
    session: Session, statements: list[str]
) -> None:
    assert article_repository.get_by_canonical_urls(session, canonical_urls=[]) == {}
    assert statements == []


def test_batch_lookup_uses_one_query_per_chunk(
    session: Session, statements: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    articles = [make_article(session) for _ in range(5)]
    monkeypatch.setattr(article_repository, "LOOKUP_CHUNK_SIZE", 2)
    del statements[:]  # ignore the inserts above

    found = article_repository.get_by_canonical_urls(
        session, canonical_urls=[a.canonical_url for a in articles]
    )

    assert set(found) == {a.canonical_url for a in articles}
    assert len([s for s in statements if s.startswith("SELECT")]) == 3  # 2 + 2 + 1


# --- insert_article ---------------------------------------------------------------------


def test_insert_article_creates_a_row_with_database_defaults(session: Session) -> None:
    published = datetime(2026, 11, 20, 8, 30, tzinfo=UTC)

    result = article_repository.insert_article(
        session,
        canonical_url="https://news.example.com/a",
        original_url="https://news.example.com/a?utm_source=rss",
        title="A title",
        description="About A",
        author="Ada",
        image_url="https://news.example.com/a.png",
        published_at=published,
    )

    assert result.created is True
    article = result.article
    assert article.id is not None
    assert article.title == "A title"
    assert article.original_url == "https://news.example.com/a?utm_source=rss"
    assert article.description == "About A"
    assert article.author == "Ada"
    assert article.image_url == "https://news.example.com/a.png"
    assert article.published_at == published
    assert article.ingested_at is not None
    assert article.created_at is not None
    assert article.updated_at is not None
    assert article_count(session) == 1


def test_insert_article_optional_fields_default_to_null(session: Session) -> None:
    article = article_repository.insert_article(
        session,
        canonical_url="https://news.example.com/min",
        original_url="https://news.example.com/min",
        title="Minimal",
    ).article

    assert (
        article.description,
        article.author,
        article.image_url,
        article.published_at,
    ) == (None, None, None, None)


def test_inserting_a_duplicate_canonical_url_returns_the_existing_article(
    session: Session, statements: list[str]
) -> None:
    first = article_repository.insert_article(
        session,
        canonical_url="https://news.example.com/dup",
        original_url="https://news.example.com/dup",
        title="First title",
        description="First description",
    )

    second = article_repository.insert_article(
        session,
        canonical_url="https://news.example.com/dup",
        original_url="https://news.example.com/dup?utm_source=other",
        title="Second title",
        description="Second description",
        author="Someone",
    )

    assert first.created is True
    assert second.created is False
    assert second.article.id == first.article.id
    # The existing row is returned exactly as stored; nothing was overwritten.
    assert second.article.title == "First title"
    assert second.article.description == "First description"
    assert second.article.author is None
    assert article_count(session) == 1
    # The conflict never raised, so the transaction is still healthy ...
    assert session.scalar(text("SELECT 1")) == 1
    # ... because it is handled by the database, on the named constraint.
    assert any(
        "ON CONFLICT ON CONSTRAINT uq_articles_canonical_url DO NOTHING" in s
        for s in statements
    )


def test_insert_article_conflict_does_not_consume_state_for_later_inserts(
    session: Session,
) -> None:
    for _ in range(3):
        article_repository.insert_article(
            session,
            canonical_url="https://news.example.com/same",
            original_url="https://news.example.com/same",
            title="Same",
        )
    other = article_repository.insert_article(
        session,
        canonical_url="https://news.example.com/other",
        original_url="https://news.example.com/other",
        title="Other",
    )

    assert other.created is True
    assert article_count(session) == 2


def test_insert_article_with_identical_urls_but_different_case_are_distinct(
    session: Session,
) -> None:
    lower = article_repository.insert_article(
        session,
        canonical_url="https://news.example.com/x",
        original_url="https://news.example.com/x",
        title="x",
    )
    upper = article_repository.insert_article(
        session,
        canonical_url="https://news.example.com/X",
        original_url="https://news.example.com/X",
        title="X",
    )

    assert lower.created and upper.created
    assert lower.article.id != upper.article.id


def test_insert_article_still_enforces_not_null_columns(session: Session) -> None:
    with pytest.raises(IntegrityError), session.begin_nested():
        article_repository.insert_article(
            session,
            canonical_url="https://news.example.com/n",
            original_url="https://news.example.com/n",
            title=None,  # type: ignore[arg-type]
        )

    assert article_count(session) == 0


# --- fill_missing_metadata --------------------------------------------------------------


def age_updated_at(session: Session, article: Article) -> datetime:
    """Move ``updated_at`` far into the past so a later bump is unmistakable."""
    old = datetime(2020, 1, 1, tzinfo=UTC)
    session.execute(
        text("UPDATE articles SET updated_at = :old WHERE id = :id"),
        {"old": old, "id": article.id},
    )
    session.refresh(article)
    return old


def test_missing_description_and_image_are_filled(session: Session) -> None:
    article = make_article(session)
    old = age_updated_at(session, article)

    changed = article_repository.fill_missing_metadata(
        session,
        article_id=article.id,
        description="New description",
        image_url="https://news.example.com/new.png",
    )

    assert changed is True
    session.refresh(article)
    assert article.description == "New description"
    assert article.image_url == "https://news.example.com/new.png"
    assert article.updated_at > old


def test_existing_values_are_never_overwritten(session: Session) -> None:
    article = make_article(
        session,
        description="Original description",
        image_url="https://news.example.com/original.png",
    )
    old = age_updated_at(session, article)

    changed = article_repository.fill_missing_metadata(
        session,
        article_id=article.id,
        description="Replacement",
        image_url="https://news.example.com/replacement.png",
    )

    assert changed is False
    session.refresh(article)
    assert article.description == "Original description"
    assert article.image_url == "https://news.example.com/original.png"
    assert article.updated_at == old  # no real change, no bump


@pytest.mark.parametrize(
    ("stored", "expected_description", "expected_image"),
    [
        # description present, image missing: only the image is filled
        (
            {"description": "Keep me"},
            "Keep me",
            "https://news.example.com/filled.png",
        ),
        # image present, description missing: only the description is filled
        (
            {"image_url": "https://news.example.com/keep.png"},
            "Filled",
            "https://news.example.com/keep.png",
        ),
    ],
    ids=["image-only", "description-only"],
)
def test_only_the_missing_column_is_filled(
    session: Session,
    stored: dict[str, str],
    expected_description: str,
    expected_image: str,
) -> None:
    article = make_article(session, **stored)

    changed = article_repository.fill_missing_metadata(
        session,
        article_id=article.id,
        description="Filled",
        image_url="https://news.example.com/filled.png",
    )

    assert changed is True
    session.refresh(article)
    assert article.description == expected_description
    assert article.image_url == expected_image


def test_none_arguments_change_nothing_and_send_no_query(
    session: Session, statements: list[str]
) -> None:
    article = make_article(session)
    del statements[:]

    changed = article_repository.fill_missing_metadata(
        session, article_id=article.id, description=None, image_url=None
    )

    assert changed is False
    assert statements == []
    session.refresh(article)
    assert (article.description, article.image_url) == (None, None)


def test_one_provided_value_leaves_the_other_column_alone(session: Session) -> None:
    article = make_article(session)

    assert article_repository.fill_missing_metadata(
        session, article_id=article.id, description="Only this"
    )

    session.refresh(article)
    assert article.description == "Only this"
    assert article.image_url is None


def test_fill_is_idempotent(session: Session) -> None:
    article = make_article(session)

    first = article_repository.fill_missing_metadata(
        session, article_id=article.id, description="One"
    )
    second = article_repository.fill_missing_metadata(
        session, article_id=article.id, description="Two"
    )

    assert (first, second) == (True, False)
    session.refresh(article)
    assert article.description == "One"


def test_fill_for_an_unknown_article_is_false(session: Session) -> None:
    assert (
        article_repository.fill_missing_metadata(
            session, article_id=987_654_321, description="x"
        )
        is False
    )


def test_fill_does_not_touch_other_articles_or_other_columns(session: Session) -> None:
    target = make_article(session, title="Target", author="Ada")
    other = make_article(session, title="Other")

    article_repository.fill_missing_metadata(
        session, article_id=target.id, description="Only the target"
    )

    session.refresh(target)
    session.refresh(other)
    assert target.description == "Only the target"
    assert (target.title, target.author) == ("Target", "Ada")
    assert other.description is None


def test_fill_updates_a_loaded_instance_without_refresh(session: Session) -> None:
    article = make_article(session)  # loaded in the session's identity map

    article_repository.fill_missing_metadata(
        session, article_id=article.id, description="Visible at once"
    )

    assert article.description == "Visible at once"


# --- add_source_mapping: both unique rules ------------------------------------------------


def test_mapping_is_created(session: Session) -> None:
    article, source = make_article(session), make_source(session)

    result = article_repository.add_source_mapping(
        session, article_id=article.id, source_id=source.id, external_guid="guid-1"
    )

    assert result.outcome is SourceLinkOutcome.CREATED
    assert result.mapping.id is not None
    assert result.mapping.article_id == article.id
    assert result.mapping.source_id == source.id
    assert result.mapping.external_guid == "guid-1"
    assert result.mapping.first_seen_at is not None
    assert mapping_count(session) == 1


def test_repeating_the_same_mapping_is_idempotent(session: Session) -> None:
    article, source = make_article(session), make_source(session)
    created = article_repository.add_source_mapping(
        session, article_id=article.id, source_id=source.id, external_guid="guid-1"
    )

    again = article_repository.add_source_mapping(
        session, article_id=article.id, source_id=source.id, external_guid="guid-1"
    )

    assert again.outcome is SourceLinkOutcome.ALREADY_LINKED
    assert again.mapping.id == created.mapping.id
    assert mapping_count(session) == 1
    assert session.scalar(text("SELECT 1")) == 1  # transaction still healthy


def test_existing_pair_keeps_its_own_guid(session: Session) -> None:
    article, source = make_article(session), make_source(session)
    article_repository.add_source_mapping(
        session, article_id=article.id, source_id=source.id, external_guid="old-guid"
    )

    result = article_repository.add_source_mapping(
        session, article_id=article.id, source_id=source.id, external_guid="new-guid"
    )

    assert result.outcome is SourceLinkOutcome.ALREADY_LINKED
    assert result.mapping.external_guid == "old-guid"  # never rewritten
    assert (
        article_repository.get_source_mapping_by_guid(
            session, source_id=source.id, external_guid="new-guid"
        )
        is None
    )


def test_existing_pair_without_guid_is_not_given_one(session: Session) -> None:
    article, source = make_article(session), make_source(session)
    article_repository.add_source_mapping(
        session, article_id=article.id, source_id=source.id, external_guid=None
    )

    result = article_repository.add_source_mapping(
        session, article_id=article.id, source_id=source.id, external_guid="late-guid"
    )

    assert result.outcome is SourceLinkOutcome.ALREADY_LINKED
    assert result.mapping.external_guid is None


def test_a_guid_used_for_another_article_is_a_conflict_not_a_reassignment(
    session: Session,
) -> None:
    first, second = make_article(session), make_article(session)
    source = make_source(session)
    owner = article_repository.add_source_mapping(
        session, article_id=first.id, source_id=source.id, external_guid="shared"
    )

    result = article_repository.add_source_mapping(
        session, article_id=second.id, source_id=source.id, external_guid="shared"
    )

    assert result.outcome is SourceLinkOutcome.GUID_CONFLICT
    assert result.mapping.id == owner.mapping.id  # the row that owns the GUID
    assert result.mapping.article_id == first.id
    # Nothing was written for the second article, and the GUID did not move.
    assert mapping_count(session, article_id=second.id) == 0
    assert mapping_count(session) == 1
    assert owner.mapping.external_guid == "shared"
    assert session.scalar(text("SELECT 1")) == 1


def test_guid_conflict_wins_when_the_pair_also_exists_without_that_guid(
    session: Session,
) -> None:
    first, second = make_article(session), make_article(session)
    source = make_source(session)
    article_repository.add_source_mapping(
        session, article_id=first.id, source_id=source.id, external_guid="shared"
    )
    own = article_repository.add_source_mapping(
        session, article_id=second.id, source_id=source.id, external_guid=None
    )

    result = article_repository.add_source_mapping(
        session, article_id=second.id, source_id=source.id, external_guid="shared"
    )

    assert result.outcome is SourceLinkOutcome.GUID_CONFLICT
    assert result.mapping.article_id == first.id
    assert own.mapping.external_guid is None  # not moved onto the second article


def test_the_same_guid_in_another_source_is_allowed(session: Session) -> None:
    article = make_article(session)
    first_source, second_source = make_source(session), make_source(session)

    first = article_repository.add_source_mapping(
        session, article_id=article.id, source_id=first_source.id, external_guid="g"
    )
    second = article_repository.add_source_mapping(
        session, article_id=article.id, source_id=second_source.id, external_guid="g"
    )

    assert first.outcome is second.outcome is SourceLinkOutcome.CREATED
    assert mapping_count(session) == 2


def test_the_same_article_can_be_mapped_by_two_sources_with_different_guids(
    session: Session,
) -> None:
    article = make_article(session)
    first_source, second_source = make_source(session), make_source(session)

    results = [
        article_repository.add_source_mapping(
            session, article_id=article.id, source_id=source.id, external_guid=guid
        )
        for source, guid in ((first_source, "a"), (second_source, "b"))
    ]

    assert [r.outcome for r in results] == [SourceLinkOutcome.CREATED] * 2


def test_entries_without_a_guid_are_unconstrained_by_the_guid_rule(
    session: Session,
) -> None:
    first, second = make_article(session), make_article(session)
    source = make_source(session)

    results = [
        article_repository.add_source_mapping(
            session, article_id=article.id, source_id=source.id, external_guid=None
        )
        for article in (first, second)
    ]

    assert [r.outcome for r in results] == [SourceLinkOutcome.CREATED] * 2
    assert mapping_count(session, source_id=source.id) == 2


def test_a_missing_article_or_source_raises_a_foreign_key_error(
    session: Session,
) -> None:
    article, source = make_article(session), make_source(session)

    with pytest.raises(IntegrityError), session.begin_nested():
        article_repository.add_source_mapping(
            session, article_id=987_654_321, source_id=source.id, external_guid="g"
        )
    with pytest.raises(IntegrityError), session.begin_nested():
        article_repository.add_source_mapping(
            session, article_id=article.id, source_id=987_654_321, external_guid="g"
        )

    assert mapping_count(session) == 0


@pytest.mark.parametrize(
    ("constraint", "second_pair", "guids"),
    [
        # same article and source: (article_id, source_id)
        ("uq_article_sources_article_id_source_id", "same-article", ("a", "b")),
        # different articles, same source and GUID: partial (source_id, guid)
        ("uq_article_sources_source_id_external_guid", "other-article", ("g", "g")),
    ],
)
def test_both_unique_rules_exist_in_the_database_as_named(
    session: Session, constraint: str, second_pair: str, guids: tuple[str, str]
) -> None:
    """The conflicts that ``add_source_mapping`` absorbs are exactly these two."""
    first, other = make_article(session), make_article(session)
    source = make_source(session)
    second_article = first if second_pair == "same-article" else other
    session.add(
        ArticleSource(article_id=first.id, source_id=source.id, external_guid=guids[0])
    )
    session.flush()

    with pytest.raises(IntegrityError) as error, session.begin_nested():
        session.add(
            ArticleSource(
                article_id=second_article.id,
                source_id=source.id,
                external_guid=guids[1],
            )
        )
        session.flush()

    assert is_unique_violation(error.value, constraint)


def test_a_changed_url_with_the_same_guid_keeps_the_original_article(
    session: Session,
) -> None:
    """Identity rule: the GUID mapping identifies the article, not the URL."""
    source = make_source(session)
    original = make_article(session, canonical_url="https://news.example.com/old")
    article_repository.add_source_mapping(
        session, article_id=original.id, source_id=source.id, external_guid="stable"
    )
    new_url = "https://news.example.com/moved"

    # 1. Looking up by the new URL finds nothing: it would look like a new article.
    assert (
        article_repository.get_by_canonical_urls(session, canonical_urls=[new_url])
        == {}
    )
    # 2. The GUID lookup, done first, identifies the existing article.
    mapping = article_repository.get_source_mappings_by_guids(
        session, source_id=source.id, external_guids=["stable"]
    )["stable"]
    assert mapping.article_id == original.id
    # 3. If a caller ignored that and created an article for the new URL anyway,
    #    the GUID still cannot be attached to it.
    duplicate = article_repository.insert_article(
        session, canonical_url=new_url, original_url=new_url, title="Moved"
    ).article
    result = article_repository.add_source_mapping(
        session, article_id=duplicate.id, source_id=source.id, external_guid="stable"
    )
    assert result.outcome is SourceLinkOutcome.GUID_CONFLICT
    assert result.mapping.article_id == original.id


# --- mapping lookups --------------------------------------------------------------------


def test_lookup_by_guid_is_scoped_to_the_source(session: Session) -> None:
    article = make_article(session)
    first_source, second_source = make_source(session), make_source(session)
    mapping = article_repository.add_source_mapping(
        session, article_id=article.id, source_id=first_source.id, external_guid="g"
    ).mapping

    assert (
        article_repository.get_source_mapping_by_guid(
            session, source_id=first_source.id, external_guid="g"
        )
        == mapping
    )
    assert (
        article_repository.get_source_mapping_by_guid(
            session, source_id=second_source.id, external_guid="g"
        )
        is None
    )
    assert (
        article_repository.get_source_mapping_by_guid(
            session,
            source_id=first_source.id,
            external_guid="G",  # case-sensitive
        )
        is None
    )


def test_batch_guid_lookup(
    session: Session, monkeypatch: pytest.MonkeyPatch, statements: list[str]
) -> None:
    source, other_source = make_source(session), make_source(session)
    articles = [make_article(session) for _ in range(3)]
    for index, article in enumerate(articles):
        article_repository.add_source_mapping(
            session,
            article_id=article.id,
            source_id=source.id,
            external_guid=f"g{index}",
        )
    article_repository.add_source_mapping(  # same GUID, another source
        session,
        article_id=articles[0].id,
        source_id=other_source.id,
        external_guid="g9",
    )
    monkeypatch.setattr(article_repository, "LOOKUP_CHUNK_SIZE", 2)
    del statements[:]

    found = article_repository.get_source_mappings_by_guids(
        session, source_id=source.id, external_guids=["g0", "g1", "g2", "g9", "g0", "x"]
    )

    assert {guid: m.article_id for guid, m in found.items()} == {
        "g0": articles[0].id,
        "g1": articles[1].id,
        "g2": articles[2].id,
    }
    assert len([s for s in statements if s.startswith("SELECT")]) == 3  # 2 + 2 + 1


def test_batch_guid_lookup_of_nothing_sends_no_query(
    session: Session, statements: list[str]
) -> None:
    source = make_source(session)
    del statements[:]

    assert (
        article_repository.get_source_mappings_by_guids(
            session, source_id=source.id, external_guids=[]
        )
        == {}
    )
    assert statements == []


# --- assign_category --------------------------------------------------------------------


def test_category_assignment_is_idempotent(session: Session) -> None:
    article = make_article(session)
    (category_id,) = category_ids(session, 1)

    first = article_repository.assign_category(
        session, article_id=article.id, category_id=category_id
    )
    again = article_repository.assign_category(
        session, article_id=article.id, category_id=category_id
    )

    assert (first, again) == (True, False)
    assert (
        session.scalar(
            select(func.count())
            .select_from(ArticleCategory)
            .where(ArticleCategory.article_id == article.id)
        )
        == 1
    )
    assert session.scalar(text("SELECT 1")) == 1  # transaction still healthy


def test_repeated_assignment_keeps_the_stored_confidence_score(
    session: Session,
) -> None:
    article = make_article(session)
    (category_id,) = category_ids(session, 1)
    article_repository.assign_category(
        session,
        article_id=article.id,
        category_id=category_id,
        confidence_score=Decimal("0.5000"),
    )

    changed = article_repository.assign_category(
        session,
        article_id=article.id,
        category_id=category_id,
        confidence_score=Decimal("0.9000"),
    )

    assert changed is False
    stored = session.scalar(
        select(ArticleCategory.confidence_score).where(
            ArticleCategory.article_id == article.id
        )
    )
    assert stored == Decimal("0.5000")


def test_a_category_can_be_assigned_without_a_score(session: Session) -> None:
    article = make_article(session)
    (category_id,) = category_ids(session, 1)

    article_repository.assign_category(
        session, article_id=article.id, category_id=category_id
    )

    assert (
        session.scalar(
            select(ArticleCategory.confidence_score).where(
                ArticleCategory.article_id == article.id
            )
        )
        is None
    )


def test_different_categories_and_articles_are_independent(session: Session) -> None:
    first, second = make_article(session), make_article(session)
    category_a, category_b = category_ids(session, 2)

    results = [
        article_repository.assign_category(
            session, article_id=article.id, category_id=category
        )
        for article, category in (
            (first, category_a),
            (first, category_b),
            (second, category_a),
        )
    ]

    assert results == [True, True, True]


@pytest.mark.parametrize("score", [Decimal("-0.0001"), Decimal("1.0001")])
def test_out_of_range_confidence_score_is_rejected(
    session: Session, score: Decimal
) -> None:
    article = make_article(session)
    (category_id,) = category_ids(session, 1)

    with pytest.raises(IntegrityError) as error, session.begin_nested():
        article_repository.assign_category(
            session,
            article_id=article.id,
            category_id=category_id,
            confidence_score=score,
        )

    assert "confidence_score_range" in error.value.orig.diag.constraint_name


def test_boundary_confidence_scores_are_accepted(session: Session) -> None:
    low, high = make_article(session), make_article(session)
    (category_id,) = category_ids(session, 1)

    assert article_repository.assign_category(
        session, article_id=low.id, category_id=category_id, confidence_score=Decimal(0)
    )
    assert article_repository.assign_category(
        session,
        article_id=high.id,
        category_id=category_id,
        confidence_score=Decimal(1),
    )


def test_unknown_article_or_category_is_a_foreign_key_error(session: Session) -> None:
    article = make_article(session)
    (category_id,) = category_ids(session, 1)

    with pytest.raises(IntegrityError), session.begin_nested():
        article_repository.assign_category(
            session, article_id=article.id, category_id=987_654_321
        )
    with pytest.raises(IntegrityError), session.begin_nested():
        article_repository.assign_category(
            session, article_id=987_654_321, category_id=category_id
        )


# --- Transaction ownership ----------------------------------------------------------------


def test_article_repository_never_commits_rolls_back_or_opens_savepoints(
    session: Session, test_db: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    (category_id,) = category_ids(session, 1)
    source = make_source(session)
    other = make_article(session)
    transaction_events: list[str] = []
    for name in (
        "commit",
        "rollback",
        "savepoint",
        "rollback_savepoint",
        "release_savepoint",
    ):
        event.listen(
            test_db,
            name,
            lambda *args, _name=name: transaction_events.append(_name),
        )

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("a repository ended the transaction")

    monkeypatch.setattr(Session, "commit", forbidden)
    monkeypatch.setattr(Session, "rollback", forbidden)

    inserted = article_repository.insert_article(
        session,
        canonical_url="https://news.example.com/tx",
        original_url="https://news.example.com/tx",
        title="Tx",
    )
    article_repository.insert_article(  # the conflict path as well
        session,
        canonical_url="https://news.example.com/tx",
        original_url="https://news.example.com/tx",
        title="Tx",
    )
    article_repository.get_by_canonical_urls(
        session, canonical_urls=[inserted.article.canonical_url]
    )
    article_repository.fill_missing_metadata(
        session, article_id=inserted.article.id, description="d", image_url="i"
    )
    for _ in range(2):  # created, then already linked
        article_repository.add_source_mapping(
            session,
            article_id=inserted.article.id,
            source_id=source.id,
            external_guid="g",
        )
    article_repository.add_source_mapping(  # conflict path
        session, article_id=other.id, source_id=source.id, external_guid="g"
    )
    article_repository.get_source_mapping_by_guid(
        session, source_id=source.id, external_guid="g"
    )
    article_repository.get_source_mappings_by_guids(
        session, source_id=source.id, external_guids=["g"]
    )
    for _ in range(2):
        article_repository.assign_category(
            session, article_id=inserted.article.id, category_id=category_id
        )

    assert transaction_events == []
    assert session.in_transaction()
    assert test_db.in_transaction()
    assert article_count(session) == 2

    # Control: the probes above do fire when a savepoint really is used.
    with session.begin_nested():
        session.execute(text("SELECT 1"))  # a SAVEPOINT is created on first use
    assert "savepoint" in transaction_events
    assert "release_savepoint" in transaction_events
