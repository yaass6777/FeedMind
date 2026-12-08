"""Unit tests for password hashing and JWT helpers (no database needed)."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from conftest import SECRET

from app.core import config
from app.core.config import Settings
from app.core.security import (
    InvalidTokenError,
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)

PASSWORD = "correct horse battery staple"


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[pytest.MonkeyPatch]:
    """Isolate from the real environment, root .env and the cached settings."""
    for name in (
        "APP_NAME",
        "APP_ENV",
        "DEBUG",
        "SECRET_KEY",
        "DATABASE_URL",
        "CORS_ORIGINS",
        "JWT_ALGORITHM",
        "ACCESS_TOKEN_EXPIRE_MINUTES",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    config.get_settings.cache_clear()
    yield monkeypatch
    config.get_settings.cache_clear()


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "secret_key": SECRET,
        "database_url": "postgresql+psycopg://user:pass@localhost:5432/feedmind_test",
        "cors_origins": "http://localhost:5173",
    }
    values.update(overrides)
    return Settings(**values)


@pytest.fixture
def settings() -> Settings:
    return make_settings()


# --- Password hashing -------------------------------------------------------


def test_hash_differs_from_plaintext_and_is_argon2() -> None:
    hashed = hash_password(PASSWORD)

    assert hashed != PASSWORD
    assert PASSWORD not in hashed
    assert hashed.startswith("$argon2")


def test_hashing_same_password_twice_uses_different_salts() -> None:
    assert hash_password(PASSWORD) != hash_password(PASSWORD)


def test_correct_password_verifies() -> None:
    assert verify_password(PASSWORD, hash_password(PASSWORD)) is True


def test_incorrect_password_fails_verification() -> None:
    hashed = hash_password(PASSWORD)

    assert verify_password("wrong password", hashed) is False
    assert verify_password(PASSWORD.upper(), hashed) is False
    assert verify_password("", hashed) is False


@pytest.mark.parametrize("stored", ["", "not-a-hash", "$argon2id$garbage"])
def test_malformed_stored_hash_fails_verification(stored: str) -> None:
    assert verify_password(PASSWORD, stored) is False


def test_non_ascii_password_round_trips() -> None:
    password = "pässwörd-密码-🔐"

    assert verify_password(password, hash_password(password)) is True


# --- Access token creation and decoding --------------------------------------


def test_token_round_trip_returns_subject(settings: Settings) -> None:
    token = create_access_token(42, settings=settings)

    payload = decode_access_token(token, settings=settings)

    assert payload.subject == "42"


def test_string_subject_is_preserved(settings: Settings) -> None:
    token = create_access_token("user-abc", settings=settings)

    assert decode_access_token(token, settings=settings).subject == "user-abc"


def test_token_contains_sub_exp_and_iat_claims(settings: Settings) -> None:
    token = create_access_token(7, settings=settings)

    claims = jwt.decode(token, SECRET, algorithms=["HS256"])

    assert claims["sub"] == "7"
    assert isinstance(claims["exp"], int)
    assert isinstance(claims["iat"], int)
    assert claims["exp"] > claims["iat"]


def test_default_expiry_is_thirty_minutes(settings: Settings) -> None:
    before = datetime.now(UTC) - timedelta(seconds=2)
    payload = decode_access_token(
        create_access_token(1, settings=settings), settings=settings
    )
    after = datetime.now(UTC) + timedelta(seconds=2)

    assert payload.expires_at.tzinfo is not None
    assert payload.expires_at - payload.issued_at == timedelta(minutes=30)
    assert (
        before + timedelta(minutes=30)
        <= payload.expires_at
        <= after + timedelta(minutes=30)
    )


def test_expiry_follows_configured_minutes() -> None:
    settings = make_settings(access_token_expire_minutes=5)

    payload = decode_access_token(
        create_access_token(1, settings=settings), settings=settings
    )

    assert payload.expires_at - payload.issued_at == timedelta(minutes=5)


def test_explicit_expires_delta_overrides_setting(settings: Settings) -> None:
    token = create_access_token(1, expires_delta=timedelta(hours=2), settings=settings)

    payload = decode_access_token(token, settings=settings)

    assert payload.expires_at - payload.issued_at == timedelta(hours=2)


def test_empty_subject_cannot_be_issued(settings: Settings) -> None:
    with pytest.raises(ValueError):
        create_access_token("", settings=settings)


def test_default_settings_come_from_get_settings(
    isolated_env: pytest.MonkeyPatch,
) -> None:
    isolated_env.setenv("SECRET_KEY", SECRET)
    isolated_env.setenv(
        "DATABASE_URL", "postgresql+psycopg://user:pass@localhost:5432/feedmind_test"
    )
    isolated_env.setenv("CORS_ORIGINS", "http://localhost:5173")

    token = create_access_token(9)

    assert decode_access_token(token).subject == "9"


# --- Rejection of bad tokens -------------------------------------------------


def test_expired_token_is_rejected(settings: Settings) -> None:
    token = create_access_token(
        1, expires_delta=timedelta(seconds=-10), settings=settings
    )

    with pytest.raises(InvalidTokenError):
        decode_access_token(token, settings=settings)


def test_token_signed_with_another_key_is_rejected(settings: Settings) -> None:
    other = make_settings(secret_key="o" * 40)
    token = create_access_token(1, settings=other)

    with pytest.raises(InvalidTokenError):
        decode_access_token(token, settings=settings)


def test_tampered_token_is_rejected(settings: Settings) -> None:
    """Swapping in another payload while keeping the original signature fails."""
    header, _, signature = create_access_token(1, settings=settings).split(".")
    forged_payload = jwt.encode(
        {"sub": "2", "iat": 1, "exp": 4_000_000_000}, "x" * 40, algorithm="HS256"
    ).split(".")[1]

    with pytest.raises(InvalidTokenError):
        decode_access_token(f"{header}.{forged_payload}.{signature}", settings=settings)


@pytest.mark.parametrize(
    "token",
    ["", "garbage", "a.b.c", "only.two", "....", "Bearer abc.def.ghi"],
)
def test_malformed_tokens_are_rejected(settings: Settings, token: str) -> None:
    with pytest.raises(InvalidTokenError):
        decode_access_token(token, settings=settings)


def test_unsigned_alg_none_token_is_rejected(settings: Settings) -> None:
    token = jwt.encode(
        {"sub": "1", "iat": 1, "exp": 4_000_000_000}, key=None, algorithm="none"
    )

    with pytest.raises(InvalidTokenError):
        decode_access_token(token, settings=settings)


def test_token_with_different_algorithm_is_rejected() -> None:
    """Same (long enough) key, but a token signed with HS512 is not accepted by HS256."""
    key = "k" * 64
    settings = make_settings(secret_key=key)
    token = jwt.encode(
        {"sub": "1", "iat": 1, "exp": 4_000_000_000}, key, algorithm="HS512"
    )

    with pytest.raises(InvalidTokenError):
        decode_access_token(token, settings=settings)


@pytest.mark.parametrize(
    "claims",
    [
        {"iat": 1, "exp": 4_000_000_000},  # no sub
        {"sub": "1", "iat": 1},  # no exp
        {"sub": "1", "exp": 4_000_000_000},  # no iat
        {"sub": "", "iat": 1, "exp": 4_000_000_000},  # empty sub
        {"sub": 1, "iat": 1, "exp": 4_000_000_000},  # non-string sub
    ],
)
def test_token_missing_or_invalid_required_claims_is_rejected(
    settings: Settings, claims: dict[str, object]
) -> None:
    token = jwt.encode(claims, SECRET, algorithm="HS256")

    with pytest.raises(InvalidTokenError):
        decode_access_token(token, settings=settings)


# --- Timestamp claim validation ----------------------------------------------
# These tokens are correctly signed with the configured key, so each failure
# comes from claim validation, not from signature verification.

FUTURE = 4_000_000_000  # year 2096


def signed_token(**claims: object) -> str:
    return jwt.encode({"sub": "1", **claims}, SECRET, algorithm="HS256")


def test_control_token_with_integer_timestamps_is_accepted(settings: Settings) -> None:
    """Guards the tests below: a correctly signed, well-formed token passes."""
    payload = decode_access_token(signed_token(iat=1, exp=FUTURE), settings=settings)

    assert payload.expires_at == datetime.fromtimestamp(FUTURE, UTC)
    assert payload.issued_at == datetime.fromtimestamp(1, UTC)


def test_float_timestamps_are_accepted(settings: Settings) -> None:
    payload = decode_access_token(
        signed_token(iat=1.5, exp=FUTURE + 0.5), settings=settings
    )

    assert payload.expires_at == datetime.fromtimestamp(FUTURE + 0.5, UTC)
    assert payload.expires_at.tzinfo is UTC


@pytest.mark.parametrize("exp", [str(FUTURE), "tomorrow", "", None, [FUTURE], {}])
def test_non_numeric_exp_is_rejected(settings: Settings, exp: object) -> None:
    with pytest.raises(InvalidTokenError):
        decode_access_token(signed_token(iat=1, exp=exp), settings=settings)


@pytest.mark.parametrize("iat", ["1", "now", "", None, [1], {}])
def test_non_numeric_iat_is_rejected(settings: Settings, iat: object) -> None:
    with pytest.raises(InvalidTokenError):
        decode_access_token(signed_token(iat=iat, exp=FUTURE), settings=settings)


@pytest.mark.parametrize("value", [True, False])
def test_boolean_exp_is_rejected(settings: Settings, value: bool) -> None:
    with pytest.raises(InvalidTokenError):
        decode_access_token(signed_token(iat=1, exp=value), settings=settings)


@pytest.mark.parametrize("value", [True, False])
def test_boolean_iat_is_rejected(settings: Settings, value: bool) -> None:
    """PyJWT itself accepts ``iat: true``; our own validation must not."""
    with pytest.raises(InvalidTokenError):
        decode_access_token(signed_token(iat=value, exp=FUTURE), settings=settings)


@pytest.mark.parametrize("exp", [10**20, 10**308, 1e300])
def test_out_of_range_exp_is_rejected(settings: Settings, exp: object) -> None:
    """Not expired as far as PyJWT is concerned, but not a representable datetime."""
    with pytest.raises(InvalidTokenError):
        decode_access_token(signed_token(iat=1, exp=exp), settings=settings)


@pytest.mark.parametrize("iat", [-(10**15), -(10**20), -1e300])
def test_out_of_range_iat_is_rejected(settings: Settings, iat: object) -> None:
    with pytest.raises(InvalidTokenError):
        decode_access_token(signed_token(iat=iat, exp=FUTURE), settings=settings)


@pytest.mark.parametrize(
    "claims",
    [
        {"iat": 1, "exp": str(FUTURE)},
        {"iat": "1", "exp": FUTURE},
        {"iat": True, "exp": FUTURE},
        {"iat": 1, "exp": 10**20},
        {"iat": -(10**15), "exp": FUTURE},
    ],
)
def test_invalid_timestamps_raise_only_invalid_token_error(
    settings: Settings, claims: dict[str, object]
) -> None:
    """No TypeError/OverflowError/OSError/ValueError leaks; message is fixed."""
    with pytest.raises(InvalidTokenError) as excinfo:
        decode_access_token(signed_token(**claims), settings=settings)

    error = excinfo.value
    assert str(error) == "Invalid or expired token"
    # Raised outright (no context) or with the original error suppressed.
    assert error.__cause__ is None
    assert error.__context__ is None or error.__suppress_context__


@pytest.mark.parametrize(
    "claims",
    [
        {"iat": 1, "exp": float("inf")},
        {"iat": 1, "exp": float("-inf")},
        {"iat": 1, "exp": float("nan")},
        {"iat": float("inf"), "exp": FUTURE},
        {"iat": float("-inf"), "exp": FUTURE},
        {"iat": float("nan"), "exp": FUTURE},
        {"iat": 1, "exp": [FUTURE]},
        {"iat": 1, "exp": {"value": FUTURE}},
        {"iat": [1], "exp": FUTURE},
        {"iat": {"value": 1}, "exp": FUTURE},
    ],
    ids=[
        "exp-inf",
        "exp-neg-inf",
        "exp-nan",
        "iat-inf",
        "iat-neg-inf",
        "iat-nan",
        "exp-list",
        "exp-dict",
        "iat-list",
        "iat-dict",
    ],
)
def test_infinite_nan_and_container_timestamps_are_rejected(
    settings: Settings, claims: dict[str, object]
) -> None:
    """Correctly signed tokens whose int() conversion in PyJWT cannot succeed."""
    with pytest.raises(InvalidTokenError) as excinfo:
        decode_access_token(signed_token(**claims), settings=settings)

    assert str(excinfo.value) == "Invalid or expired token"
    assert excinfo.value.__cause__ is None


@pytest.mark.parametrize(
    "raised",
    [
        TypeError("int() argument must be ... SECRET-DETAIL"),
        OverflowError("cannot convert float infinity to integer SECRET-DETAIL"),
        ValueError("cannot convert float NaN to integer SECRET-DETAIL"),
    ],
    ids=["TypeError", "OverflowError", "ValueError"],
)
def test_conversion_errors_escaping_pyjwt_become_invalid_token_error(
    settings: Settings, isolated_env: pytest.MonkeyPatch, raised: Exception
) -> None:
    """If a PyJWT version lets these escape jwt.decode(), they are still translated."""
    token = create_access_token(1, settings=settings)

    def failing_decode(*args: object, **kwargs: object) -> dict[str, object]:
        raise raised

    isolated_env.setattr(jwt, "decode", failing_decode)

    with pytest.raises(InvalidTokenError) as excinfo:
        decode_access_token(token, settings=settings)

    error = excinfo.value
    assert str(error) == "Invalid or expired token"
    assert "SECRET-DETAIL" not in f"{error!s} {error!r}"
    assert error.__cause__ is None
    assert error.__suppress_context__ is True


def test_error_message_never_contains_token_or_secret(settings: Settings) -> None:
    token = create_access_token(1, settings=make_settings(secret_key="o" * 40))

    with pytest.raises(InvalidTokenError) as excinfo:
        decode_access_token(token, settings=settings)

    text = f"{excinfo.value!s} {excinfo.value!r}"
    assert token not in text
    assert SECRET not in text
    assert excinfo.value.__cause__ is None
    assert excinfo.value.__suppress_context__ is True
