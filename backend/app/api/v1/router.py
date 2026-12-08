"""Aggregates all version 1 API routers; mounted under ``/api/v1``."""

from fastapi import APIRouter

from app.api.v1 import (
    articles,
    auth,
    bookmarks,
    categories,
    feed,
    feedback,
    health,
    preferences,
    reading,
    sources,
    user_sources,
    users,
)

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(users.router)
api_router.include_router(user_sources.router)
api_router.include_router(preferences.router)
api_router.include_router(sources.router)
api_router.include_router(categories.router)
api_router.include_router(articles.router)
api_router.include_router(feed.router)
api_router.include_router(bookmarks.router)
api_router.include_router(reading.router)
api_router.include_router(feedback.router)
