"""Public representations of a user (never includes credentials)."""

from pydantic import BaseModel, ConfigDict

from app.core.datetime_utils import UtcDatetime


class UserPublic(BaseModel):
    """The fields of a user that may be returned to API clients.

    Deliberately has no ``password_hash``, ``is_active`` or ``updated_at``: with
    ``from_attributes`` only the fields declared here are read from the ORM row.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    email: str
    created_at: UtcDatetime
