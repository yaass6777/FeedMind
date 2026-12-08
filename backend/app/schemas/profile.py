"""Request schema for updating the current user's profile."""

from typing import Annotated, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.schemas.auth import NAME_MAX_LENGTH, clean_email_input

NameStr = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=NAME_MAX_LENGTH),
]


class UpdateProfileRequest(BaseModel):
    """Partial update: only the supplied fields change.

    Both columns are NOT NULL, so the fields are typed as non-optional; the
    ``None`` default only marks "not supplied" (defaults are not validated), while
    an explicit ``null`` in the request is rejected. ``model_fields_set`` tells the
    service which fields were actually sent. Unknown fields (``is_active``,
    ``password_hash``, ...) are rejected rather than ignored.
    """

    model_config = ConfigDict(extra="forbid")

    name: NameStr = None  # type: ignore[assignment]
    email: EmailStr = None  # type: ignore[assignment]

    @field_validator("email", mode="before")
    @classmethod
    def _clean_email(cls, value: object) -> object:
        return clean_email_input(value)

    @model_validator(mode="after")
    def _at_least_one_field(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("At least one field must be provided")
        return self
