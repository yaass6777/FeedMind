"""Article representations and the browsing/feed query parameters.

Articles are shared content: everyone sees the same metadata. The interaction
fields (``is_bookmarked``, ``is_read``, ``feedback``) describe the *authenticated*
user only. Articles store metadata, never bodies; readers follow ``original_url``
to the publisher.
"""

from enum import StrEnum
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field

from app.core.datetime_utils import UtcDatetime
from app.db.base import BIGINT_MAX
from app.models.enums import FeedbackType
from app.repositories.article_read import ArticleRecord
from app.schemas.pagination import PaginationParams
from app.schemas.source import CategorySummary


class SourceSummary(BaseModel):
    """A source that lists the article (active or not)."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str


class ArticlePublic(BaseModel):
    id: int
    title: str
    description: str | None
    original_url: str  # the publisher's page, for external navigation
    canonical_url: str  # normalized identity used for de-duplication
    author: str | None
    image_url: str | None  # not extracted yet, so currently always null
    published_at: UtcDatetime | None
    # An article can be listed by several sources and belong to several
    # categories: never assume exactly one.
    sources: list[SourceSummary]
    categories: list[CategorySummary]
    is_bookmarked: bool
    is_read: bool
    feedback: FeedbackType | None

    @classmethod
    def from_record(cls, record: ArticleRecord, **extra: Any) -> Self:
        """Build from a read-repository record; ``extra`` fills subclass fields."""
        article = record.article
        return cls(
            **extra,
            id=article.id,
            title=article.title,
            description=article.description,
            original_url=article.original_url,
            canonical_url=article.canonical_url,
            author=article.author,
            image_url=article.image_url,
            published_at=article.published_at,
            sources=[SourceSummary.model_validate(s) for s in record.sources],
            categories=[CategorySummary.model_validate(c) for c in record.categories],
            is_bookmarked=record.is_bookmarked,
            is_read=record.is_read,
            feedback=record.feedback,
        )


class ArticleQueryParams(PaginationParams):
    """``/articles`` query: pagination plus optional category and source filters."""

    category_id: int | None = Field(default=None, ge=1, le=BIGINT_MAX)
    source_id: int | None = Field(default=None, ge=1, le=BIGINT_MAX)


class FeedSort(StrEnum):
    LATEST = "latest"  # chronological: newest first
    RECOMMENDED = "recommended"  # personalized ranking (master spec 9.9, 11)


class FeedQueryParams(ArticleQueryParams):
    """``/feed`` query: the article filters plus read state and sort order."""

    is_read: bool | None = None
    sort: FeedSort = FeedSort.RECOMMENDED
