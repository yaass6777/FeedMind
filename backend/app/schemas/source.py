"""Public representations of catalog sources.

Ingestion bookkeeping (``etag``, ``last_modified``, ``last_attempted_at``,
``last_successful_at``) and ``is_active`` (always true in the catalog) are not
exposed.
"""

from datetime import datetime
from typing import Any, Self

from pydantic import BaseModel, ConfigDict

from app.core.datetime_utils import UtcDatetime
from app.models.source import Source


class CategorySummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    slug: str


class _SourceFields(BaseModel):
    # The catalog fields every source representation shares.
    id: int
    name: str
    feed_url: str
    website_url: str | None
    description: str | None
    category: CategorySummary

    @classmethod
    def _from_source(cls, source: Source, **extra: Any) -> Self:
        """Build from an ORM source; ``extra`` fills the subclass's own fields."""
        return cls(
            id=source.id,
            name=source.name,
            feed_url=source.feed_url,
            website_url=source.website_url,
            description=source.description,
            category=CategorySummary.model_validate(source.category),
            **extra,
        )


class SourcePublic(_SourceFields):
    # Whether the *authenticated* user follows this source.
    is_followed: bool

    @classmethod
    def from_source(cls, source: Source, *, is_followed: bool) -> Self:
        return cls._from_source(source, is_followed=is_followed)


class FollowedSource(_SourceFields):
    """A source the authenticated user follows.

    Unlike the catalog view it includes ``is_active`` (followed sources may have
    been deactivated since) and ``followed_at``. Ingestion bookkeeping is still
    not exposed.
    """

    is_active: bool
    followed_at: UtcDatetime

    @classmethod
    def from_follow(cls, source: Source, *, followed_at: datetime) -> Self:
        return cls._from_source(
            source, is_active=source.is_active, followed_at=followed_at
        )
