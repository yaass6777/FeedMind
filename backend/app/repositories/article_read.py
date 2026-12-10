"""User-facing article reads: browsing, details, the chronological feed, the
pages of the recommended feed, the user's bookmark, history and feedback
listings, and recommendation inputs.

Read-only queries (plus a key-share lock, :func:`lock_article`); never writes,
commits or rolls back. Kept apart from the ingestion repository
(:mod:`app.repositories.article`), which only writes.

Articles are shared content; the per-user state shown with them (bookmarked,
read, feedback) and the feed's membership and exclusions are always scoped to
the ``user_id`` the caller passes, which comes from the authenticated user.

Query cost is independent of page size: one count, one page query (the user's
state is computed inside it with correlated sub-queries), then one batch query
each for the page's sources and categories. Filters use ``EXISTS``, so an article
reachable through several sources still appears once.
"""

from collections import defaultdict
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from sqlalchemy import ColumnElement, Select, exists, func, select, true
from sqlalchemy.orm import Session

from app.models.article import Article
from app.models.article_category import ArticleCategory
from app.models.article_source import ArticleSource
from app.models.bookmark import Bookmark
from app.models.category import Category
from app.models.enums import FeedbackType
from app.models.feedback import Feedback
from app.models.reading_history import ReadingHistory
from app.models.source import Source
from app.models.user_source import UserSource

# Values per ``IN (...)`` lookup, well below PostgreSQL's bound-parameter limit.
LOOKUP_CHUNK_SIZE: Final = 1000

# Newest first; undated articles last; id breaks ties so pages are stable.
CHRONOLOGICAL_ORDER: Final = (
    Article.published_at.desc().nulls_last(),
    Article.id.desc(),
)


@dataclass(frozen=True, slots=True)
class ArticleRecord:
    """An article with its sources, categories and the current user's state."""

    article: Article
    sources: tuple[Source, ...]  # ordered by when the source first listed it
    categories: tuple[Category, ...]  # ordered by category id
    is_bookmarked: bool
    is_read: bool
    feedback: FeedbackType | None


# --- Conditions -----------------------------------------------------------------------------


def _in_category(category_id: int) -> ColumnElement[bool]:
    return exists().where(
        ArticleCategory.article_id == Article.id,
        ArticleCategory.category_id == category_id,
    )


def _listed_by_source(source_id: int) -> ColumnElement[bool]:
    return exists().where(
        ArticleSource.article_id == Article.id,
        ArticleSource.source_id == source_id,
    )


def _listed_by_followed_source(user_id: int) -> ColumnElement[bool]:
    # Followed sources count whether or not they are still active.
    return exists().where(
        ArticleSource.article_id == Article.id,
        UserSource.source_id == ArticleSource.source_id,
        UserSource.user_id == user_id,
    )


# The state sub-queries correlate to ``articles`` only: the interaction listings
# also join their own table (bookmarks, reading_history, feedback) in the outer
# query, and automatic correlation would otherwise strip it from the sub-query.


def _read_by(user_id: int) -> ColumnElement[bool]:
    return (
        exists()
        .where(
            ReadingHistory.article_id == Article.id,
            ReadingHistory.user_id == user_id,
            ReadingHistory.is_read == true(),
        )
        .correlate(Article)
    )


def _bookmarked_by(user_id: int) -> ColumnElement[bool]:
    return (
        exists()
        .where(
            Bookmark.article_id == Article.id,
            Bookmark.user_id == user_id,
        )
        .correlate(Article)
    )


def _dismissed_by(user_id: int) -> ColumnElement[bool]:
    return exists().where(
        Feedback.article_id == Article.id,
        Feedback.user_id == user_id,
        Feedback.feedback_type == FeedbackType.DISMISS,
    )


def _feedback_of(user_id: int) -> ColumnElement[FeedbackType | None]:
    # At most one row per (user, article): uq_feedback_user_id_article_id.
    return (
        select(Feedback.feedback_type)
        .where(Feedback.article_id == Article.id, Feedback.user_id == user_id)
        .correlate(Article)
        .scalar_subquery()
    )


def browse_conditions(
    *, category_id: int | None = None, source_id: int | None = None
) -> list[ColumnElement[bool]]:
    """Filters for browsing every stored article (any source, active or not)."""
    conditions = []
    if category_id is not None:
        conditions.append(_in_category(category_id))
    if source_id is not None:
        conditions.append(_listed_by_source(source_id))
    return conditions


def feed_conditions(
    *,
    user_id: int,
    category_id: int | None = None,
    source_id: int | None = None,
    is_read: bool | None = None,
) -> list[ColumnElement[bool]]:
    """Filters for the user's chronological feed.

    Articles listed by a source the user follows, minus those the user dismissed.
    ``is_read`` keeps only read (True) or only unread (False) articles.
    """
    conditions = [
        _listed_by_followed_source(user_id),
        ~_dismissed_by(user_id),
        *browse_conditions(category_id=category_id, source_id=source_id),
    ]
    if is_read is not None:
        read = _read_by(user_id)
        conditions.append(read if is_read else ~read)
    return conditions


# --- Statements -----------------------------------------------------------------------------


def count_statement(conditions: Sequence[ColumnElement[bool]]) -> Select[tuple[int]]:
    return select(func.count()).select_from(Article).where(*conditions)


def _state_columns(user_id: int) -> tuple[ColumnElement, ...]:
    """The user's state for each article, computed inside the selecting query."""
    return (
        _bookmarked_by(user_id).label("is_bookmarked"),
        _read_by(user_id).label("is_read"),
        _feedback_of(user_id).label("feedback"),
    )


def page_statement(
    *,
    user_id: int,
    conditions: Sequence[ColumnElement[bool]],
    limit: int,
    offset: int,
) -> Select[tuple[Article, bool, bool, FeedbackType | None]]:
    """One ordered page of articles with the user's state in the same row."""
    return (
        select(Article, *_state_columns(user_id))
        .where(*conditions)
        .order_by(*CHRONOLOGICAL_ORDER)
        .limit(limit)
        .offset(offset)
    )


# --- Queries --------------------------------------------------------------------------------


def count_articles(db: Session, *, conditions: Sequence[ColumnElement[bool]]) -> int:
    """How many articles match ``conditions`` (from the functions above)."""
    return db.scalar(count_statement(conditions))


def list_articles(
    db: Session,
    *,
    user_id: int,
    conditions: Sequence[ColumnElement[bool]],
    limit: int,
    offset: int,
) -> list[ArticleRecord]:
    """One page of matching articles in chronological order."""
    rows = db.execute(
        page_statement(
            user_id=user_id, conditions=conditions, limit=limit, offset=offset
        )
    ).all()
    return _with_relations(db, rows)


def get_article(db: Session, *, user_id: int, article_id: int) -> ArticleRecord | None:
    """One article with the user's state, or None if it does not exist."""
    rows = db.execute(
        page_statement(
            user_id=user_id,
            conditions=[Article.id == article_id],
            limit=1,
            offset=0,
        )
    ).all()
    records = _with_relations(db, rows)
    return records[0] if records else None


def lock_article(db: Session, *, article_id: int) -> str | None:
    """Key-share lock the article until the transaction ends.

    Returns the article's ``original_url``, or None if it does not exist. Taken
    before writing a user's interaction with the article: ``FOR KEY SHARE`` stops
    the article being deleted before the commit (so the interaction's foreign key
    cannot fail) without blocking anything else, including other users'
    interactions with the same article. It writes nothing.
    """
    return db.scalar(
        select(Article.original_url)
        .where(Article.id == article_id)
        .with_for_update(read=True, key_share=True)
    )


# --- The user's interaction listings ----------------------------------------------------
#
# Same row shape as ``page_statement`` (article plus the user's state) followed by
# the interaction's own columns; each page costs one query plus the two relation
# batches. Every listing is joined to, and filtered by, the user's own rows.


def list_bookmarked(
    db: Session, *, user_id: int, limit: int, offset: int
) -> list[tuple[ArticleRecord, datetime]]:
    """The user's bookmarked articles with ``bookmarked_at``, newest bookmark first."""
    return _records_with_extras(
        db,
        select(Article, *_state_columns(user_id), Bookmark.created_at)
        .join(Bookmark, Bookmark.article_id == Article.id)
        .where(Bookmark.user_id == user_id)
        .order_by(Bookmark.created_at.desc(), Bookmark.id.desc())
        .limit(limit)
        .offset(offset),
    )


def list_opened(
    db: Session, *, user_id: int, limit: int, offset: int
) -> list[tuple[ArticleRecord, datetime, datetime]]:
    """Articles the user has opened, with first/last open, most recent open first.

    Rows created only by marking an article read (never opened) are left out.
    """
    return _records_with_extras(
        db,
        select(
            Article,
            *_state_columns(user_id),
            ReadingHistory.first_opened_at,
            ReadingHistory.last_opened_at,
        )
        .join(ReadingHistory, ReadingHistory.article_id == Article.id)
        .where(
            ReadingHistory.user_id == user_id,
            ReadingHistory.first_opened_at.is_not(None),
        )
        # Matches ix_reading_history_user_id_last_opened_at.
        .order_by(ReadingHistory.last_opened_at.desc().nulls_last())
        .order_by(ReadingHistory.id.desc())
        .limit(limit)
        .offset(offset),
    )


def list_with_feedback(
    db: Session, *, user_id: int, limit: int, offset: int
) -> list[tuple[ArticleRecord, datetime]]:
    """Articles the user gave feedback on, with its ``updated_at``, latest first."""
    return _records_with_extras(
        db,
        select(Article, *_state_columns(user_id), Feedback.updated_at)
        .join(Feedback, Feedback.article_id == Article.id)
        .where(Feedback.user_id == user_id)
        .order_by(Feedback.updated_at.desc(), Feedback.id.desc())
        .limit(limit)
        .offset(offset),
    )


def _records_with_extras(db: Session, statement: Select) -> list[tuple]:
    rows = db.execute(statement).all()
    records = _with_relations(db, rows)
    return [(record, *row[4:]) for record, row in zip(records, rows, strict=True)]


def _with_relations(db: Session, rows: Sequence) -> list[ArticleRecord]:
    """Attach sources and categories: one batch query each, none if no rows.

    Each row starts with the article and the user's three state columns; any
    further columns are ignored here.
    """
    if not rows:
        return []
    article_ids = [row[0].id for row in rows]

    sources: defaultdict[int, list[Source]] = defaultdict(list)
    for article_id, source in db.execute(
        select(ArticleSource.article_id, Source)
        .join(Source, Source.id == ArticleSource.source_id)
        .where(ArticleSource.article_id.in_(article_ids))
        .order_by(ArticleSource.article_id, ArticleSource.id)
    ):
        sources[article_id].append(source)

    categories: defaultdict[int, list[Category]] = defaultdict(list)
    for article_id, category in db.execute(
        select(ArticleCategory.article_id, Category)
        .join(Category, Category.id == ArticleCategory.category_id)
        .where(ArticleCategory.article_id.in_(article_ids))
        .order_by(ArticleCategory.article_id, Category.id)
    ):
        categories[article_id].append(category)

    return [
        ArticleRecord(
            article=article,
            sources=tuple(sources[article.id]),
            categories=tuple(categories[article.id]),
            is_bookmarked=bool(is_bookmarked),
            is_read=bool(is_read),
            feedback=None if feedback is None else FeedbackType(feedback),
        )
        for article, is_bookmarked, is_read, feedback, *_ in rows
    ]


# --- Recommendation inputs --------------------------------------------------------------


def list_candidates(
    db: Session,
    *,
    user_id: int,
    category_id: int | None = None,
    source_id: int | None = None,
    is_read: bool | None = None,
) -> list[tuple[int, datetime | None]]:
    """``(article_id, published_at)`` of every article in the user's feed.

    The same eligibility and filters as the chronological feed
    (:func:`feed_conditions`): articles listed by a source the user follows,
    each once, minus the ones the user dismissed, optionally narrowed by
    category, source and read state. Chronological order.
    """
    conditions = feed_conditions(
        user_id=user_id, category_id=category_id, source_id=source_id, is_read=is_read
    )
    return [
        (article_id, published_at)
        for article_id, published_at in db.execute(
            select(Article.id, Article.published_at)
            .where(*conditions)
            .order_by(*CHRONOLOGICAL_ORDER)
        )
    ]


def list_article_texts(db: Session) -> list[tuple[int, str, str | None]]:
    """``(article_id, title, description)`` of every stored article, by id.

    The corpus of the TF-IDF index: every article, whatever its sources, so the
    articles a user liked or opened are in it even after an unfollow.
    """
    return [
        (article_id, title, description)
        for article_id, title, description in db.execute(
            select(Article.id, Article.title, Article.description).order_by(Article.id)
        )
    ]


def list_articles_by_ids(
    db: Session, *, user_id: int, article_ids: Sequence[int]
) -> list[ArticleRecord]:
    """The given articles with the user's state, in the order of ``article_ids``.

    For one page of a ranked feed. Ids that no longer exist are skipped. Costs
    the same as a chronological page: one query plus the two relation batches
    (no query at all for an empty input).
    """
    if not article_ids:
        return []
    position = {article_id: number for number, article_id in enumerate(article_ids)}
    rows = sorted(
        db.execute(
            select(Article, *_state_columns(user_id)).where(Article.id.in_(article_ids))
        ).all(),
        key=lambda row: position[row[0].id],
    )
    return _with_relations(db, rows)


def category_ids_by_article(
    db: Session, *, article_ids: Collection[int]
) -> dict[int, frozenset[int]]:
    """The category ids of each article; articles without one are absent.

    One query per ``LOOKUP_CHUNK_SIZE`` distinct ids (none for an empty input).
    """
    unique = sorted(set(article_ids))
    found: defaultdict[int, list[int]] = defaultdict(list)
    for start in range(0, len(unique), LOOKUP_CHUNK_SIZE):
        chunk = unique[start : start + LOOKUP_CHUNK_SIZE]
        for article_id, category_id in db.execute(
            select(ArticleCategory.article_id, ArticleCategory.category_id).where(
                ArticleCategory.article_id.in_(chunk)
            )
        ):
            found[article_id].append(category_id)
    return {article_id: frozenset(ids) for article_id, ids in found.items()}
