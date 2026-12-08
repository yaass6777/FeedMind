"""Category catalog and category-preference representations.

``CategorySummary`` (in :mod:`app.schemas.source`) is the compact form embedded in
sources, articles and preferences; ``CategoryPublic`` is the full catalog entry.
"""

from typing import Annotated, Final

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.db.base import BIGINT_MAX
from app.schemas.source import CategorySummary

# Far more than the catalog holds; bounds the request size (duplicates included).
MAX_PREFERENCE_IDS: Final = 100

CategoryId = Annotated[StrictInt, Field(ge=1, le=BIGINT_MAX)]


class CategoryPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    slug: str
    description: str | None


class PreferencesPublic(BaseModel):
    """The authenticated user's selected categories, ordered by id."""

    categories: list[CategorySummary]


class ReplacePreferencesRequest(BaseModel):
    """The complete new selection; it replaces the previous one.

    Duplicate ids count once and an empty list clears the selection. Only
    JSON integers are accepted (no strings or booleans), and unknown fields such
    as ``user_id`` are rejected: the user always comes from the access token.
    """

    model_config = ConfigDict(extra="forbid")

    category_ids: list[CategoryId] = Field(max_length=MAX_PREFERENCE_IDS)
