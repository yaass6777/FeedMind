"""Bookmarks, opens and reading history, and feedback.

Every listing item is an :class:`~app.schemas.article.ArticlePublic` (metadata,
sources, categories and the authenticated user's state) plus the interaction's
own timestamps. Timestamps are returned in UTC.
"""

from datetime import datetime
from typing import Self

from pydantic import BaseModel, ConfigDict

from app.core.datetime_utils import UtcDatetime
from app.models.enums import FeedbackType
from app.repositories.article_read import ArticleRecord
from app.schemas.article import ArticlePublic

# --- Bookmarks --------------------------------------------------------------------------


class BookmarkPublic(BaseModel):
    """The bookmark just created."""

    article_id: int
    bookmarked_at: UtcDatetime


class BookmarkedArticle(ArticlePublic):
    """A bookmarked article, with when the user bookmarked it."""

    bookmarked_at: UtcDatetime

    @classmethod
    def from_bookmark(cls, record: ArticleRecord, *, bookmarked_at: datetime) -> Self:
        return cls.from_record(record, bookmarked_at=bookmarked_at)


# --- Opens and reading history ----------------------------------------------------------


class OpenedArticle(BaseModel):
    """The result of opening an article: where to send the reader, and the opens.

    The frontend opens ``original_url`` (the publisher's page) in a new tab.
    """

    article_id: int
    original_url: str
    first_opened_at: UtcDatetime
    last_opened_at: UtcDatetime


class HistoryArticle(ArticlePublic):
    """An article the user has opened, with the first and latest opens."""

    first_opened_at: UtcDatetime
    last_opened_at: UtcDatetime

    @classmethod
    def from_history(
        cls,
        record: ArticleRecord,
        *,
        first_opened_at: datetime,
        last_opened_at: datetime,
    ) -> Self:
        return cls.from_record(
            record, first_opened_at=first_opened_at, last_opened_at=last_opened_at
        )


# --- Feedback ---------------------------------------------------------------------------


class SetFeedbackRequest(BaseModel):
    """The user's feedback on the article; it replaces any earlier feedback.

    Unknown fields such as ``user_id`` are rejected: the user always comes from
    the access token.
    """

    model_config = ConfigDict(extra="forbid")

    feedback_type: FeedbackType


class FeedbackPublic(BaseModel):
    """The user's current feedback on one article."""

    article_id: int
    feedback_type: FeedbackType
    created_at: UtcDatetime  # first feedback on this article
    updated_at: UtcDatetime  # last change of feedback_type


class FeedbackArticle(ArticlePublic):
    """An article the user gave feedback on (``feedback`` holds the type)."""

    feedback_updated_at: UtcDatetime

    @classmethod
    def from_feedback(
        cls, record: ArticleRecord, *, feedback_updated_at: datetime
    ) -> Self:
        return cls.from_record(record, feedback_updated_at=feedback_updated_at)
