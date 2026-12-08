"""Limit/offset pagination (master specification, section 9.9).

Routes take the query parameters as a model::

    def list_things(page: Annotated[PaginationParams, Query()]) -> ...

and wrap results as ``DataResponse[Page[ThingPublic]]``, built with
``Page.of(items, total=total, params=page)``, giving::

    {"data": {"items": [...], "total": 42, "limit": 20, "offset": 0}}

Invalid values are rejected by the existing validation handler (HTTP 422).
"""

from typing import Self

from pydantic import BaseModel, Field

DEFAULT_LIMIT = 20
MAX_LIMIT = 100


class PaginationParams(BaseModel):
    limit: int = Field(default=DEFAULT_LIMIT, ge=1, le=MAX_LIMIT)
    offset: int = Field(default=0, ge=0)


class Page[T](BaseModel):
    """One page of results plus the information needed to fetch the others."""

    items: list[T]
    total: int  # number of matching records across all pages
    limit: int
    offset: int

    @classmethod
    def of(cls, items: list[T], *, total: int, params: PaginationParams) -> Self:
        """The page of ``items``, echoing the requested ``limit`` and ``offset``."""
        return cls(items=items, total=total, limit=params.limit, offset=params.offset)
