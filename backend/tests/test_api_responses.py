"""API response and error conventions, exercised through ``create_app()``.

Test-only routes are added to the real application, so the handlers under test
are exactly the ones production uses. No database is needed.
"""

from datetime import timedelta
from typing import Annotated, Any

import pytest
from conftest import CORS, DB_URL, SECRET, bearer
from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field
from sqlalchemy.exc import OperationalError

from app import main
from app.core.config import Settings
from app.core.dependencies import get_current_user
from app.core.errors import ApiError
from app.core.security import create_access_token
from app.db.session import get_db
from app.models import User
from app.schemas.response import DataResponse, error_responses

pytestmark = pytest.mark.usefixtures("isolated_env")

LEAK_MARKER = "super-secret-internal-detail"


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "secret_key": SECRET,
        "database_url": DB_URL,
        "cors_origins": CORS,
    }
    values.update(overrides)
    return Settings(**values)


class Item(BaseModel):
    name: str = Field(min_length=1, max_length=20)
    email: str | None = Field(default=None, pattern=r"^[^@\s]+@[^@\s]+$")
    password: str = Field(min_length=8)


class ItemRead(BaseModel):
    id: int
    name: str


class FakeSession:
    """Just enough Session for get_current_user: returns one fixed user."""

    def __init__(self, user: User | None) -> None:
        self.user = user

    def scalar(self, statement: Any) -> User | None:
        return self.user


def build_app(settings: Settings | None = None, user: User | None = None) -> FastAPI:
    app = main.create_app(settings or make_settings())

    @app.get("/test/item", response_model=DataResponse[ItemRead])
    def read_item() -> DataResponse[ItemRead]:
        return DataResponse(data=ItemRead(id=7, name="widget"))

    @app.get("/test/items", response_model=DataResponse[list[ItemRead]])
    def read_items() -> DataResponse[list[ItemRead]]:
        return DataResponse(data=[ItemRead(id=1, name="a"), ItemRead(id=2, name="b")])

    @app.post("/test/item", response_model=DataResponse[ItemRead], status_code=201)
    def create_item(item: Item) -> DataResponse[ItemRead]:
        return DataResponse(data=ItemRead(id=1, name=item.name))

    @app.get("/test/query")
    def query(limit: Annotated[int, Query(ge=1, le=100)] = 20) -> dict[str, int]:
        return {"limit": limit}

    @app.get("/test/http-error")
    def http_error(code: int) -> None:
        raise HTTPException(status_code=code, detail="Something specific happened")

    @app.get("/test/http-error-with-headers")
    def http_error_with_headers() -> None:
        raise HTTPException(
            status_code=429,
            detail="Slow down",
            headers={"Retry-After": "30", "X-Test": "kept"},
        )

    @app.get("/test/http-error-dict-detail")
    def http_error_dict_detail() -> None:
        raise HTTPException(status_code=400, detail={"internal": LEAK_MARKER})

    @app.get("/test/http-500-detail")
    def http_500_detail() -> None:
        raise HTTPException(status_code=500, detail=LEAK_MARKER)

    @app.get("/test/api-error")
    def api_error() -> None:
        raise ApiError(409, "EMAIL_ALREADY_REGISTERED", "That email is already used.")

    @app.get("/test/api-error-5xx")
    def api_error_5xx(code: int) -> None:
        raise ApiError(
            code,
            "STORAGE_UNAVAILABLE",
            f"{LEAK_MARKER}: postgresql://user:pw@db/feedmind",
            headers={"Retry-After": "5"},
        )

    @app.get(
        "/test/documented/{item_id}",
        response_model=DataResponse[ItemRead],
        responses=error_responses(400, 401, 403, 404, 409, 422, 500),
    )
    def documented(item_id: int) -> DataResponse[ItemRead]:
        return DataResponse(data=ItemRead(id=item_id, name="documented"))

    @app.get("/test/no-content-error")
    def no_content_error() -> None:
        raise HTTPException(status_code=304)

    @app.get("/test/boom")
    def boom() -> None:
        raise RuntimeError(f"{LEAK_MARKER}: postgresql://user:pw@db/feedmind")

    @app.get("/test/db-boom")
    def db_boom() -> None:
        raise OperationalError(
            f"SELECT password_hash FROM users WHERE email = '{LEAK_MARKER}'",
            {"password": LEAK_MARKER},
            Exception("connection to server at db:5432 refused"),
        )

    @app.get("/test/me", response_model=DataResponse[ItemRead])
    def me(user: Annotated[User, Depends(get_current_user)]) -> DataResponse[ItemRead]:
        return DataResponse(data=ItemRead(id=user.id, name=user.name))

    app.dependency_overrides[get_db] = lambda: FakeSession(user)
    return app


@pytest.fixture
def client() -> TestClient:
    # raise_server_exceptions=False: see the 500 response a real client receives.
    return TestClient(build_app(), raise_server_exceptions=False)


def assert_error(
    response: Any, status_code: int, code: str, message: str | None = None
) -> dict[str, Any]:
    assert response.status_code == status_code
    assert response.headers["content-type"] == "application/json"
    body = response.json()
    assert list(body) == ["error"]
    assert list(body["error"]) == ["code", "message"]
    assert body["error"]["code"] == code
    if message is not None:
        assert body["error"]["message"] == message
    return body["error"]


# --- Success envelope ----------------------------------------------------------


def test_success_response_wraps_payload_in_data(client: TestClient) -> None:
    response = client.get("/test/item")

    assert response.status_code == 200
    assert response.json() == {"data": {"id": 7, "name": "widget"}}


def test_success_response_can_wrap_a_list(client: TestClient) -> None:
    response = client.get("/test/items")

    assert response.json() == {"data": [{"id": 1, "name": "a"}, {"id": 2, "name": "b"}]}


def test_success_response_keeps_its_status_code(client: TestClient) -> None:
    response = client.post("/test/item", json={"name": "n", "password": "longenough"})

    assert response.status_code == 201
    assert response.json() == {"data": {"id": 1, "name": "n"}}


def test_success_envelope_is_documented_in_openapi(client: TestClient) -> None:
    schema = client.app.openapi()["paths"]["/test/item"]["get"]["responses"]["200"]

    ref = schema["content"]["application/json"]["schema"]["$ref"]
    assert ref.endswith("DataResponse_ItemRead_")


# --- Health endpoint is unchanged ------------------------------------------------


def test_health_endpoint_keeps_its_own_structure(client: TestClient) -> None:
    response = client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert "data" not in response.json()


# --- HTTPException ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("status_code", "code"),
    [
        (400, "BAD_REQUEST"),
        (401, "UNAUTHORIZED"),
        (403, "FORBIDDEN"),
        (404, "NOT_FOUND"),
        (409, "CONFLICT"),
        (429, "TOO_MANY_REQUESTS"),
        (418, "CLIENT_ERROR"),
        (503, "SERVICE_UNAVAILABLE"),
        (504, "SERVER_ERROR"),
    ],
)
def test_http_exception_uses_envelope_status_and_generic_code(
    client: TestClient, status_code: int, code: str
) -> None:
    response = client.get("/test/http-error", params={"code": status_code})

    error = assert_error(response, status_code, code)
    if status_code < 500:
        assert error["message"] == "Something specific happened"


def test_5xx_http_exception_detail_is_not_exposed(client: TestClient) -> None:
    response = client.get("/test/http-500-detail")

    error = assert_error(
        response, 500, "INTERNAL_SERVER_ERROR", "Internal Server Error"
    )
    assert LEAK_MARKER not in str(error)


def test_non_string_detail_is_not_exposed(client: TestClient) -> None:
    response = client.get("/test/http-error-dict-detail")

    assert_error(response, 400, "BAD_REQUEST", "Bad Request")
    assert LEAK_MARKER not in response.text


def test_http_exception_headers_are_preserved(client: TestClient) -> None:
    response = client.get("/test/http-error-with-headers")

    assert_error(response, 429, "TOO_MANY_REQUESTS", "Slow down")
    assert response.headers["retry-after"] == "30"
    assert response.headers["x-test"] == "kept"


def test_api_error_carries_its_own_code_and_message(client: TestClient) -> None:
    response = client.get("/test/api-error")

    assert_error(
        response, 409, "EMAIL_ALREADY_REGISTERED", "That email is already used."
    )


@pytest.mark.parametrize("status_code", [500, 502, 503])
def test_5xx_api_error_message_is_not_exposed(
    client: TestClient, status_code: int
) -> None:
    response = client.get("/test/api-error-5xx", params={"code": status_code})

    expected_message = {500: "Internal Server Error", 502: "Bad Gateway"}.get(
        status_code, "Service Unavailable"
    )
    # Status, custom code and headers are kept; only the message is replaced.
    error = assert_error(response, status_code, "STORAGE_UNAVAILABLE", expected_message)
    assert response.headers["retry-after"] == "5"
    assert LEAK_MARKER not in response.text
    assert "postgresql://" not in response.text
    assert LEAK_MARKER not in str(error)


def test_4xx_api_error_message_is_still_exposed(client: TestClient) -> None:
    """The 5xx protection must not hide client-safe messages of 4xx ApiErrors."""
    response = client.get("/test/api-error")

    assert response.json()["error"]["message"] == "That email is already used."


def test_unknown_route_uses_the_envelope(client: TestClient) -> None:
    response = client.get("/no/such/route")

    assert_error(response, 404, "NOT_FOUND", "Not Found")


def test_method_not_allowed_uses_envelope_and_keeps_allow_header(
    client: TestClient,
) -> None:
    response = client.post("/api/v1/health")

    assert_error(response, 405, "METHOD_NOT_ALLOWED", "Method Not Allowed")
    assert "GET" in response.headers["allow"]


def test_bodyless_status_stays_bodyless(client: TestClient) -> None:
    response = client.get("/test/no-content-error")

    assert response.status_code == 304
    assert response.content == b""


# --- Validation errors -----------------------------------------------------------


def test_body_validation_error_uses_envelope(client: TestClient) -> None:
    response = client.post("/test/item", json={"name": "", "password": "x"})

    assert_error(response, 422, "VALIDATION_ERROR", "Request validation failed.")


def test_missing_body_and_malformed_json_use_envelope(client: TestClient) -> None:
    missing = client.post("/test/item")
    malformed = client.post(
        "/test/item", content="{not json", headers={"Content-Type": "application/json"}
    )

    assert_error(missing, 422, "VALIDATION_ERROR")
    assert_error(malformed, 422, "VALIDATION_ERROR")


@pytest.mark.parametrize("value", ["0", "101", "abc"])
def test_query_validation_error_uses_envelope(client: TestClient, value: str) -> None:
    response = client.get("/test/query", params={"limit": value})

    assert_error(response, 422, "VALIDATION_ERROR", "Request validation failed.")


def test_valid_query_still_succeeds(client: TestClient) -> None:
    assert client.get("/test/query", params={"limit": "5"}).json() == {"limit": 5}


def test_validation_error_does_not_echo_submitted_values(client: TestClient) -> None:
    submitted = "not-an-email-hunter2"
    response = client.post(
        "/test/item",
        json={"name": "ok", "email": submitted, "password": "short"},
    )

    assert response.status_code == 422
    assert "hunter2" not in response.text
    assert submitted not in response.text
    assert "short" not in response.text


# --- Unexpected exceptions -------------------------------------------------------


def test_unexpected_exception_returns_generic_500(client: TestClient) -> None:
    response = client.get("/test/boom")

    assert_error(
        response, 500, "INTERNAL_SERVER_ERROR", "An unexpected error occurred."
    )


@pytest.mark.parametrize("path", ["/test/boom", "/test/db-boom"])
def test_unexpected_exception_leaks_no_internal_detail(
    client: TestClient, path: str
) -> None:
    response = client.get(path)

    assert response.status_code == 500
    text = f"{response.text} {dict(response.headers)}"
    for forbidden in (
        LEAK_MARKER,
        "postgresql://",
        "Traceback",
        "RuntimeError",
        "OperationalError",
        "SELECT",
        "password_hash",
        "db:5432",
        "File ",
    ):
        assert forbidden not in text


def test_debug_mode_does_not_expose_a_traceback() -> None:
    """Starlette's debug page would bypass the 500 handler; it must stay off."""
    app = build_app(make_settings(debug=True))
    client = TestClient(app, raise_server_exceptions=False)

    response = client.get("/test/boom")

    assert app.debug is False
    assert_error(
        response, 500, "INTERNAL_SERVER_ERROR", "An unexpected error occurred."
    )
    assert "text/html" not in response.headers["content-type"]
    assert LEAK_MARKER not in response.text


def test_unexpected_exception_is_still_raised_for_server_logging() -> None:
    """Starlette re-raises after responding, so the server can log the cause."""
    client = TestClient(build_app())  # raise_server_exceptions=True

    with pytest.raises(RuntimeError, match=LEAK_MARKER):
        client.get("/test/boom")


# --- CORS on error responses -------------------------------------------------------


def test_unexpected_500_includes_cors_headers_for_allowed_origin(
    client: TestClient,
) -> None:
    """A browser frontend must be able to read the JSON of a 500 response."""
    response = client.get("/test/boom", headers={"Origin": CORS})

    assert_error(
        response, 500, "INTERNAL_SERVER_ERROR", "An unexpected error occurred."
    )
    assert response.headers["access-control-allow-origin"] == CORS


def test_unexpected_500_has_no_cors_headers_for_unlisted_origin(
    client: TestClient,
) -> None:
    response = client.get("/test/boom", headers={"Origin": "http://evil.example.com"})

    assert response.status_code == 500
    assert "access-control-allow-origin" not in response.headers


@pytest.mark.parametrize(
    "path", ["/test/http-error?code=404", "/no/such/route", "/test/query?limit=0"]
)
def test_other_error_responses_include_cors_headers(
    client: TestClient, path: str
) -> None:
    response = client.get(path, headers={"Origin": CORS})

    assert response.status_code >= 400
    assert response.headers["access-control-allow-origin"] == CORS


def test_cors_preflight_still_answered_by_the_outer_layer(client: TestClient) -> None:
    response = client.options(
        "/test/boom",
        headers={"Origin": CORS, "Access-Control-Request-Method": "GET"},
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == CORS


def test_application_is_still_a_fastapi_instance_with_state_and_openapi() -> None:
    app = build_app()

    assert isinstance(app, FastAPI)
    assert app.state.settings.secret_key.get_secret_value() == SECRET
    assert app.openapi()["info"]["title"] == "FeedMind"
    assert get_db in app.dependency_overrides


# --- OpenAPI documentation of the error envelope ---------------------------------


ERROR_REF = "#/components/schemas/ErrorResponse"


def test_error_responses_helper_references_the_error_envelope() -> None:
    mapping = error_responses(401, 404)

    assert set(mapping) == {401, 404}
    for entry in mapping.values():
        assert entry["model"].__name__ == "ErrorResponse"
        assert entry["description"]


def test_error_responses_returns_independent_copies() -> None:
    first = error_responses(404)
    first[404]["description"] = "changed"

    assert error_responses(404)[404]["description"] != "changed"


def test_error_responses_rejects_undocumented_status() -> None:
    with pytest.raises(ValueError):
        error_responses(418)


@pytest.mark.parametrize(
    "status_code", ["400", "401", "403", "404", "409", "422", "500"]
)
def test_documented_route_describes_each_error_envelope(
    client: TestClient, status_code: str
) -> None:
    operation = client.app.openapi()["paths"]["/test/documented/{item_id}"]["get"]

    schema = operation["responses"][status_code]["content"]["application/json"][
        "schema"
    ]
    assert schema == {"$ref": ERROR_REF}


def test_documented_422_replaces_fastapis_default_validation_schema(
    client: TestClient,
) -> None:
    openapi = client.app.openapi()
    documented = openapi["paths"]["/test/documented/{item_id}"]["get"]["responses"]
    undocumented = openapi["paths"]["/test/query"]["get"]["responses"]

    assert documented["422"]["content"]["application/json"]["schema"]["$ref"] == (
        ERROR_REF
    )
    assert "HTTPValidationError" in str(undocumented["422"])


def test_error_envelope_schema_is_in_openapi_components(client: TestClient) -> None:
    schemas = client.app.openapi()["components"]["schemas"]

    assert schemas["ErrorResponse"]["required"] == ["error"]
    assert schemas["ErrorBody"]["required"] == ["code", "message"]


def test_documentation_does_not_change_runtime_behaviour(client: TestClient) -> None:
    """The route documents a 422, but the runtime error is the same envelope."""
    response = client.get("/test/documented/not-a-number")

    assert_error(response, 422, "VALIDATION_ERROR", "Request validation failed.")
    assert client.get("/test/documented/3").json() == {
        "data": {"id": 3, "name": "documented"}
    }


def test_health_endpoint_documentation_is_unchanged(client: TestClient) -> None:
    responses = client.app.openapi()["paths"]["/api/v1/health"]["get"]["responses"]

    assert set(responses) == {"200"}


# --- Authentication errors --------------------------------------------------------


def assert_auth_error(response: Any) -> None:
    error = assert_error(
        response, 401, "UNAUTHORIZED", "Could not validate credentials"
    )
    assert error == {
        "code": "UNAUTHORIZED",
        "message": "Could not validate credentials",
    }
    assert response.headers["www-authenticate"] == "Bearer"


def test_missing_credentials_use_envelope_and_www_authenticate(
    client: TestClient,
) -> None:
    assert_auth_error(client.get("/test/me"))


def test_invalid_token_uses_envelope_and_www_authenticate(client: TestClient) -> None:
    assert_auth_error(client.get("/test/me", headers=bearer("garbage")))


def test_expired_token_uses_envelope_and_www_authenticate(client: TestClient) -> None:
    token = create_access_token(1, expires_delta=timedelta(seconds=-5))

    assert_auth_error(client.get("/test/me", headers=bearer(token)))


def test_unknown_user_uses_envelope_and_www_authenticate(client: TestClient) -> None:
    assert_auth_error(client.get("/test/me", headers=bearer(create_access_token(5))))


def test_inactive_user_uses_envelope_and_www_authenticate() -> None:
    inactive = User(
        id=5, name="Gone", email="g@example.com", password_hash="x", is_active=False
    )
    client = TestClient(build_app(user=inactive), raise_server_exceptions=False)

    assert_auth_error(client.get("/test/me", headers=bearer(create_access_token(5))))


def test_authenticated_request_uses_data_envelope() -> None:
    active = User(
        id=5, name="Ada", email="a@example.com", password_hash="x", is_active=True
    )
    client = TestClient(build_app(user=active), raise_server_exceptions=False)

    response = client.get("/test/me", headers=bearer(create_access_token(5)))

    assert response.status_code == 200
    assert response.json() == {"data": {"id": 5, "name": "Ada"}}
