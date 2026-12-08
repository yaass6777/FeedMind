"""Articles, their per-source mappings and their categories.

Database operations only: select, insert, update and flush. Never commits or rolls
back; the ingestion service owns the transaction.

Every write that can legitimately collide with an existing row is a single
PostgreSQL ``INSERT ... ON CONFLICT DO NOTHING``. A collision is therefore an
ordinary result the caller can act on, never an exception that would abort the
caller's transaction, and two concurrent writers cannot both fail or both win.

``article_sources`` has two unique rules, and both are handled by
``add_source_mapping``:

- ``uq_article_sources_article_id_source_id``: one mapping per (article, source);
- ``uq_article_sources_source_id_external_guid`` (partial, GUID not NULL): within a
  source a GUID identifies exactly one article.

Identity rule for callers: when a source already has a mapping for an external
GUID, that mapping identifies the existing article, even if the feed now reports a
different canonical URL. Look the GUID up first (``get_source_mappings_by_guids``)
and only then fall back to the canonical URL. ``add_source_mapping`` never moves a
GUID to another article: it reports ``GUID_CONFLICT`` instead.
"""

from collections.abc import Collection, Iterator
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Final

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models.article import Article
from app.models.article_category import ArticleCategory
from app.models.article_source import ArticleSource

ARTICLE_CANONICAL_URL_CONSTRAINT: Final = "uq_articles_canonical_url"
ARTICLE_CATEGORY_PRIMARY_KEY: Final = "pk_article_categories"

# Values per ``IN (...)`` lookup. PostgreSQL allows 65535 bound parameters per
# statement; chunking keeps any feed size far below that.
LOOKUP_CHUNK_SIZE: Final = 1000


class SourceLinkOutcome(StrEnum):
    """What ``add_source_mapping`` did."""

    # A new mapping row was inserted.
    CREATED = "created"
    # The article was already mapped to the source; nothing was changed. The
    # existing mapping is returned and keeps its own ``external_guid``, even if
    # the one passed in differs.
    ALREADY_LINKED = "already_linked"
    # The source already uses this GUID for a *different* article. Nothing was
    # written. The returned mapping is the one that owns the GUID.
    GUID_CONFLICT = "guid_conflict"


@dataclass(frozen=True, slots=True)
class SourceLinkResult:
    outcome: SourceLinkOutcome
    # CREATED: the new row. ALREADY_LINKED: the existing (article, source) row.
    # GUID_CONFLICT: the row of the other article that owns the GUID.
    mapping: ArticleSource


@dataclass(frozen=True, slots=True)
class ArticleInsertResult:
    article: Article
    created: bool  # False: another row already had this canonical URL


def _chunks(values: Collection[str]) -> Iterator[list[str]]:
    unique = list(dict.fromkeys(values))  # de-duplicated, order kept
    for start in range(0, len(unique), LOOKUP_CHUNK_SIZE):
        yield unique[start : start + LOOKUP_CHUNK_SIZE]


# --- Articles -------------------------------------------------------------------------


def get_by_canonical_urls(
    db: Session, *, canonical_urls: Collection[str]
) -> dict[str, Article]:
    """The existing articles for these canonical URLs, keyed by canonical URL.

    One query per ``LOOKUP_CHUNK_SIZE`` distinct URLs (none for an empty input).
    URLs without an article are simply absent from the result.
    """
    found: dict[str, Article] = {}
    for chunk in _chunks(canonical_urls):
        statement = select(Article).where(Article.canonical_url.in_(chunk))
        for article in db.scalars(statement):
            found[article.canonical_url] = article
    return found


def insert_article(
    db: Session,
    *,
    canonical_url: str,
    original_url: str,
    title: str,
    description: str | None = None,
    author: str | None = None,
    image_url: str | None = None,
    published_at: datetime | None = None,
) -> ArticleInsertResult:
    """Insert an article unless its canonical URL already exists (race-safe).

    Uses ``ON CONFLICT ON CONSTRAINT uq_articles_canonical_url DO NOTHING``, so a
    duplicate never raises, even when another transaction inserts the same URL at
    the same moment (the statement then waits for that transaction and yields to
    it). ``created`` is True for a new row. Otherwise the existing article is
    returned unchanged; use ``fill_missing_metadata`` to complete it.
    """
    statement = (
        pg_insert(Article)
        .values(
            canonical_url=canonical_url,
            original_url=original_url,
            title=title,
            description=description,
            author=author,
            image_url=image_url,
            published_at=published_at,
        )
        .on_conflict_do_nothing(constraint=ARTICLE_CANONICAL_URL_CONSTRAINT)
        .returning(Article)
    )
    inserted = db.scalars(statement).one_or_none()
    if inserted is not None:
        return ArticleInsertResult(article=inserted, created=True)

    existing = db.scalar(select(Article).where(Article.canonical_url == canonical_url))
    if existing is None:  # the conflicting row vanished: not a normal outcome
        raise RuntimeError("canonical URL conflict could not be resolved")
    return ArticleInsertResult(article=existing, created=False)


def fill_missing_metadata(
    db: Session,
    *,
    article_id: int,
    description: str | None = None,
    image_url: str | None = None,
) -> bool:
    """Fill ``description`` / ``image_url`` only where the article has NULL there.

    A non-NULL stored value is never overwritten, and a ``None`` argument never
    changes anything. The check and the write are one ``UPDATE``, so a concurrent
    writer cannot be overwritten either. Returns True if any column changed (then
    ``updated_at`` is refreshed by the model's ``onupdate``); False if there was
    nothing to fill or the article does not exist.
    """
    values = {}
    missing = []
    if description is not None:
        values["description"] = func.coalesce(Article.description, description)
        missing.append(Article.description.is_(None))
    if image_url is not None:
        values["image_url"] = func.coalesce(Article.image_url, image_url)
        missing.append(Article.image_url.is_(None))
    if not values:
        return False
    result = db.execute(
        update(Article)
        .where(Article.id == article_id, or_(*missing))
        .values(**values)
        .execution_options(synchronize_session="fetch")
    )
    return result.rowcount > 0


# --- Article <-> source mappings -------------------------------------------------------


def get_source_mapping_by_guid(
    db: Session, *, source_id: int, external_guid: str
) -> ArticleSource | None:
    """The mapping that gives ``external_guid`` its article within the source."""
    return db.scalar(
        select(ArticleSource).where(
            ArticleSource.source_id == source_id,
            ArticleSource.external_guid == external_guid,
        )
    )


def get_source_mappings_by_guids(
    db: Session, *, source_id: int, external_guids: Collection[str]
) -> dict[str, ArticleSource]:
    """The source's existing mappings for these GUIDs, keyed by GUID (batch form)."""
    found: dict[str, ArticleSource] = {}
    for chunk in _chunks(external_guids):
        statement = select(ArticleSource).where(
            ArticleSource.source_id == source_id,
            ArticleSource.external_guid.in_(chunk),
        )
        for mapping in db.scalars(statement):
            found[mapping.external_guid] = mapping
    return found


def add_source_mapping(
    db: Session,
    *,
    article_id: int,
    source_id: int,
    external_guid: str | None,
) -> SourceLinkResult:
    """Map the article to the source, idempotently and without moving GUIDs.

    One ``INSERT ... ON CONFLICT DO NOTHING`` (no conflict target, so it covers
    *both* unique rules: ``(article_id, source_id)`` and the partial
    ``(source_id, external_guid)``). If nothing was inserted, the two cases are told
    apart so the caller can decide:

    - the source already uses ``external_guid`` for another article:
      ``GUID_CONFLICT`` (checked first: a GUID is never silently re-pointed);
    - otherwise the article is already mapped to the source: ``ALREADY_LINKED``,
      leaving the existing row, and its GUID, untouched.

    A missing article or source is a foreign-key error and raises.
    """
    statement = (
        pg_insert(ArticleSource)
        .values(article_id=article_id, source_id=source_id, external_guid=external_guid)
        .on_conflict_do_nothing()
        .returning(ArticleSource)
    )
    inserted = db.scalars(statement).one_or_none()
    if inserted is not None:
        return SourceLinkResult(SourceLinkOutcome.CREATED, inserted)

    if external_guid is not None:
        owner = get_source_mapping_by_guid(
            db, source_id=source_id, external_guid=external_guid
        )
        if owner is not None and owner.article_id != article_id:
            return SourceLinkResult(SourceLinkOutcome.GUID_CONFLICT, owner)

    existing = db.scalar(
        select(ArticleSource).where(
            ArticleSource.article_id == article_id,
            ArticleSource.source_id == source_id,
        )
    )
    if existing is None:  # the conflicting row vanished: not a normal outcome
        raise RuntimeError("article source conflict could not be resolved")
    return SourceLinkResult(SourceLinkOutcome.ALREADY_LINKED, existing)


# --- Article categories ----------------------------------------------------------------


def assign_category(
    db: Session,
    *,
    article_id: int,
    category_id: int,
    confidence_score: Decimal | None = None,
) -> bool:
    """Assign the category to the article; True if newly assigned.

    ``ON CONFLICT ON CONSTRAINT pk_article_categories DO NOTHING``: repeating an
    assignment is harmless and keeps the stored ``confidence_score``. A score
    outside 0..1 violates the table's CHECK and raises.
    """
    statement = (
        pg_insert(ArticleCategory)
        .values(
            article_id=article_id,
            category_id=category_id,
            confidence_score=confidence_score,
        )
        .on_conflict_do_nothing(constraint=ARTICLE_CATEGORY_PRIMARY_KEY)
        .returning(ArticleCategory.article_id)
    )
    return db.execute(statement).first() is not None
