"""FeedMind API entrypoint.

``create_app()`` builds the FastAPI application. The module-level ``app`` used
by ``uvicorn app.main:app`` is created lazily on first access, so importing this
module (e.g. in tests) does not read configuration or require environment
variables.
"""

from functools import cache
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.types import ASGIApp

from app.api.v1.router import api_router
from app.core.config import Settings, get_settings
from app.core.errors import register_exception_handlers
from app.recommendation.index_cache import TfidfIndexCache

API_V1_PREFIX = "/api/v1"
API_VERSION = "0.1.0"

# Methods used by the planned REST API (master spec, section 9).
CORS_ALLOWED_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]
CORS_ALLOWED_HEADERS = ["Authorization", "Content-Type"]


class FeedMindApp(FastAPI):
    """FastAPI application with CORS wrapped around the *entire* middleware stack.

    ``add_middleware(CORSMiddleware)`` would place CORS inside Starlette's
    ``ServerErrorMiddleware``, which builds the response for unexpected
    exceptions, so those 500s would reach browsers without CORS headers. Starlette
    recommends CORS be outermost; this wraps the finished stack instead. The
    object is still a normal ``FastAPI`` instance (``state``, ``openapi()``,
    ``dependency_overrides`` and ``include_router`` are unchanged).
    """

    def __init__(self, *, cors_origins: list[str], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._cors_origins = cors_origins

    def build_middleware_stack(self) -> ASGIApp:
        return CORSMiddleware(
            super().build_middleware_stack(),
            allow_origins=self._cors_origins,
            allow_methods=CORS_ALLOWED_METHODS,
            allow_headers=CORS_ALLOWED_HEADERS,
            # Bearer tokens are sent in the Authorization header, not cookies.
            allow_credentials=False,
        )


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build a FeedMind FastAPI application from the given (or global) settings."""
    settings = settings or get_settings()

    app = FeedMindApp(
        cors_origins=settings.cors_origins,
        title=settings.app_name,
        version=API_VERSION,
        description="Personalized RSS content aggregation and recommendation API.",
        # ``debug`` is deliberately not forwarded to FastAPI: in debug mode
        # Starlette answers unhandled exceptions with an HTML stack-trace page
        # instead of using the 500 handler, which would leak internals.
    )
    app.state.settings = settings
    # The recommended feed's TF-IDF index: one per application (so per API
    # process), built on first use and rebuilt after the TTL.
    app.state.tfidf_index_cache = TfidfIndexCache(
        ttl_seconds=settings.recommendation_index_ttl_seconds
    )
    register_exception_handlers(app)

    app.include_router(api_router, prefix=API_V1_PREFIX)
    return app


@cache
def _default_app() -> FastAPI:
    return create_app()


def __getattr__(name: str) -> FastAPI:
    # PEP 562: build ``app`` on first access (``uvicorn app.main:app``).
    if name == "app":
        return _default_app()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
