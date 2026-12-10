"""The authenticated user's feed, recommended or chronological: ``/feed``."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user
from app.db.session import get_db
from app.models.user import User
from app.recommendation.index_cache import TfidfIndexCache
from app.schemas.article import ArticlePublic, FeedQueryParams, FeedSort
from app.schemas.pagination import Page
from app.schemas.response import DataResponse, error_responses
from app.services import article as article_service

router = APIRouter(prefix="/feed", tags=["feed"])


def get_tfidf_index_cache(request: Request) -> TfidfIndexCache:
    """The application's TF-IDF index cache (``app.state``, set by ``create_app()``)."""
    return request.app.state.tfidf_index_cache


@router.get(
    "",
    response_model=DataResponse[Page[ArticlePublic]],
    responses=error_responses(401, 422),
)
def get_feed(
    params: Annotated[FeedQueryParams, Query()],
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    index_cache: Annotated[TfidfIndexCache, Depends(get_tfidf_index_cache)],
) -> DataResponse[Page[ArticlePublic]]:
    """Articles from the sources you follow, each once.

    ``sort=recommended`` (the default) ranks them for you: content similarity to
    articles you liked and opened, your selected and inferred categories, and
    recency. Articles you disliked are left out, and articles you already
    opened come after the others. Without any preference or history the order
    is newest first. ``sort=latest`` lists them newest first.

    In both orders, articles you dismissed are left out, ``category_id`` and
    ``source_id`` narrow the feed, and ``is_read`` keeps only read or only
    unread articles.
    """
    if params.sort is FeedSort.RECOMMENDED:
        result = article_service.get_recommended_feed(
            db,
            user_id=user.id,
            index_cache=index_cache,
            category_id=params.category_id,
            source_id=params.source_id,
            is_read=params.is_read,
            limit=params.limit,
            offset=params.offset,
        )
    else:
        result = article_service.get_feed(
            db,
            user_id=user.id,
            category_id=params.category_id,
            source_id=params.source_id,
            is_read=params.is_read,
            limit=params.limit,
            offset=params.offset,
        )
    items = [ArticlePublic.from_record(record) for record in result.items]
    return DataResponse(data=Page.of(items, total=result.total, params=params))
