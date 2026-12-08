"""Request and response schemas for authentication endpoints."""

from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    EmailStr,
    Field,
    StringConstraints,
    field_validator,
)

from app.schemas.user import UserPublic

# Limits mirror the users table: name VARCHAR(100), email VARCHAR(255).
NAME_MAX_LENGTH = 100
EMAIL_MAX_LENGTH = 255
# The specification defines no password rules. These are length bounds only (no
# composition rules): a minimum so trivial passwords are refused, and a maximum
# so an absurdly large body cannot be fed to the Argon2 hasher.
PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_LENGTH = 128


def clean_email_input(value: object) -> object:
    """Trim surrounding whitespace; refuse over-long or "Name <addr>" input.

    Shared by registration and login so both treat an email identically. Pydantic's
    EmailStr would accept ``Ada <ada@example.com>`` and keep only the address; the
    API expects a plain address.
    """
    if not isinstance(value, str):
        return value  # let EmailStr report the type error
    value = value.strip()
    if len(value) > EMAIL_MAX_LENGTH:
        raise ValueError("Email address is too long")
    if "<" in value or ">" in value:
        raise ValueError("Email address must not include a display name")
    return value


class RegisterRequest(BaseModel):
    name: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=NAME_MAX_LENGTH
        ),
    ]
    email: EmailStr
    # Passwords are never trimmed or otherwise altered: whitespace is significant.
    password: str = Field(
        min_length=PASSWORD_MIN_LENGTH, max_length=PASSWORD_MAX_LENGTH
    )

    @field_validator("email", mode="before")
    @classmethod
    def _clean_email(cls, value: object) -> object:
        return clean_email_input(value)


class LoginRequest(BaseModel):
    email: EmailStr
    # No minimum length beyond "not empty": login must not reveal or depend on
    # the registration policy. The maximum keeps huge bodies away from Argon2.
    # The password is never trimmed.
    password: str = Field(min_length=1, max_length=PASSWORD_MAX_LENGTH)

    @field_validator("email", mode="before")
    @classmethod
    def _clean_email(cls, value: object) -> object:
        return clean_email_input(value)


class LoginResponse(BaseModel):
    """Result of a successful login (returned inside the ``data`` envelope)."""

    access_token: str
    token_type: Literal["Bearer"] = "Bearer"
    expires_in: int  # token lifetime in seconds
    user: UserPublic
