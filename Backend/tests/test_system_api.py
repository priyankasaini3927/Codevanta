from unittest.mock import MagicMock

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field
from sqlalchemy.exc import OperationalError

from app.api.v1.auth import CSRF_HEADER_NAME
from app.core.config import Settings
from app.core.exceptions import ForbiddenError, UnauthorizedError
from app.core.security import generate_csrf_token, verify_csrf_token
from app.database.session import get_db
from app.main import create_app


def test_root_endpoint(client: TestClient) -> None:
    response = client.get("/")

    assert response.status_code == 200
    assert response.json() == {
        "success": True,
        "message": "Welcome to Codevanta API",
        "data": {
            "service": "Codevanta API",
            "version": "1.0.0",
        },
        "error": None,
    }


def test_health_endpoint(client: TestClient) -> None:
    response = client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.json() == {
        "success": True,
        "message": "Codevanta backend is running",
        "data": {
            "status": "healthy",
            "service": "Codevanta API",
        },
        "error": None,
    }


def test_database_endpoint_success(app, client: TestClient, mock_db: MagicMock) -> None:
    mock_result = MagicMock()
    mock_result.scalar.return_value = "test_codevanta"
    mock_db.execute.return_value = mock_result

    app.dependency_overrides[get_db] = lambda: mock_db
    response = client.get("/api/v1/database")

    assert response.status_code == 200
    assert response.json() == {
        "success": True,
        "message": "Database connection is healthy",
        "data": {
            "database": "test_codevanta",
            "status": "connected",
        },
        "error": None,
    }
    mock_db.execute.assert_called_once()


def test_database_endpoint_sqlalchemy_error_returns_generic_503(
    app, client: TestClient, mock_db: MagicMock
) -> None:
    mock_db.execute.side_effect = OperationalError(
        "SELECT DATABASE()",
        {},
        Exception("pymysql://admin:super_secret_pw@db.internal/prod"),
    )

    app.dependency_overrides[get_db] = lambda: mock_db
    response = client.get("/api/v1/database")

    assert response.status_code == 503
    body = response.json()
    assert body["success"] is False
    assert body["data"] is None
    assert body["error"]["code"] == "database_error"
    assert "super_secret_pw" not in response.text
    assert "pymysql" not in response.text
    assert "SELECT DATABASE()" not in response.text


def test_not_found_returns_standardized_404(client: TestClient) -> None:
    response = client.get("/api/v1/does-not-exist")

    assert response.status_code == 404
    body = response.json()
    assert body["success"] is False
    assert body["data"] is None
    assert body["error"]["code"] == "not_found"


def test_validation_error_omits_sensitive_input(app, client: TestClient) -> None:
    class SecretPayload(BaseModel):
        api_token: str = Field(min_length=12)

    @app.post("/_test/validate")
    def _validate(payload: SecretPayload):
        return payload

    response = client.post("/_test/validate", json={"api_token": "secret_123"})

    assert response.status_code == 422
    body = response.json()
    assert body["success"] is False
    assert body["error"]["code"] == "validation_error"
    assert body["error"]["details"][0]["field"] == "body.api_token"
    assert "secret_123" not in response.text


def test_unauthorized_and_forbidden_exceptions(app, client: TestClient) -> None:
    @app.get("/_test/unauthorized")
    def _unauthorized():
        raise UnauthorizedError()

    @app.get("/_test/forbidden")
    def _forbidden():
        raise ForbiddenError()

    r_401 = client.get("/_test/unauthorized")
    assert r_401.status_code == 401
    assert r_401.headers.get("www-authenticate") == "Bearer"
    assert r_401.json()["error"]["code"] == "unauthorized"

    r_403 = client.get("/_test/forbidden")
    assert r_403.status_code == 403
    assert r_403.json()["error"]["code"] == "forbidden"


def test_unhandled_exception_returns_generic_500(app, client: TestClient) -> None:
    @app.get("/_test/crash")
    def _crash():
        raise RuntimeError("internal secret db_password=topsecret")

    response = client.get("/_test/crash")

    assert response.status_code == 500
    body = response.json()
    assert body["success"] is False
    assert body["error"]["code"] == "internal_error"
    assert "topsecret" not in response.text
    assert "db_password" not in response.text


def test_production_mode_disables_docs() -> None:
    prod_settings = Settings(
        APP_ENV="production",
        DATABASE_URL="mysql+pymysql://test_user:test_pass@localhost:3306/test_codevanta",
    )
    prod_app = create_app(prod_settings)
    prod_client = TestClient(prod_app, raise_server_exceptions=False)

    for path in ("/docs", "/redoc", "/openapi.json"):
        response = prod_client.get(path)
        assert response.status_code == 404


def test_cors_preflight_and_allowed_origins(client: TestClient) -> None:
    preflight = client.options(
        "/api/v1/health",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "Authorization, Content-Type, X-CSRF-Token",
        },
    )
    assert preflight.status_code == 200
    assert (
        preflight.headers.get("access-control-allow-origin") == "http://localhost:5173"
    )
    assert preflight.headers.get("access-control-allow-credentials") == "true"
    assert (
        "x-csrf-token"
        in preflight.headers.get("access-control-allow-headers", "").lower()
    )

    disallowed = client.get(
        "/api/v1/health",
        headers={"Origin": "https://evil.example"},
    )
    assert disallowed.status_code == 200
    assert "access-control-allow-origin" not in disallowed.headers


def test_cookie_authenticated_unsafe_api_requests_verify_signed_csrf_and_origins(
    app, client: TestClient
) -> None:
    encryption_key = Fernet.generate_key().decode("utf-8")
    app.state.settings = Settings(
        CORS_ORIGINS=["http://localhost:5173"],
        TOKEN_ENCRYPTION_KEY=encryption_key,
        DATABASE_URL="mysql+pymysql://test_user:***@localhost:3306/test_codevanta",
    )

    @app.post("/api/v1/_test/cookie-write")
    def _cookie_write():
        return {"saved": True}

    session_token = "test-session"
    csrf_token = generate_csrf_token(session_token, encryption_key)
    client.cookies.set("codevanta_session", session_token)
    client.cookies.set("codevanta_csrf", csrf_token)
    url = "/api/v1/_test/cookie-write"

    good = client.post(
        url,
        headers={
            CSRF_HEADER_NAME: csrf_token,
            "Origin": "http://localhost:5173",
        },
    )
    assert good.status_code == 200

    no_origin_or_referer = client.post(url, headers={CSRF_HEADER_NAME: csrf_token})
    assert no_origin_or_referer.status_code == 200

    mismatch = client.post(url, headers={CSRF_HEADER_NAME: "different-token"})
    assert mismatch.status_code == 403

    missing_header = client.post(url)
    assert missing_header.status_code == 403

    client.cookies.delete("codevanta_csrf")
    missing_cookie = client.post(url, headers={CSRF_HEADER_NAME: csrf_token})
    assert missing_cookie.status_code == 403
    client.cookies.set("codevanta_csrf", csrf_token)

    version, nonce, signature = csrf_token.split(".")
    bad_signature = (
        f"{version}.{nonce}.{('0' if signature[-1] != '0' else '1')}{signature[:-1]}"
    )
    client.cookies.set("codevanta_csrf", bad_signature)
    invalid_signature = client.post(url, headers={CSRF_HEADER_NAME: bad_signature})
    assert invalid_signature.status_code == 403
    client.cookies.set("codevanta_csrf", csrf_token)

    other_session_token = generate_csrf_token("different-session", encryption_key)
    client.cookies.set("codevanta_csrf", other_session_token)
    session_mismatch = client.post(url, headers={CSRF_HEADER_NAME: other_session_token})
    assert session_mismatch.status_code == 403
    client.cookies.set("codevanta_csrf", csrf_token)

    untrusted_origin = client.post(
        url,
        headers={CSRF_HEADER_NAME: csrf_token, "Origin": "https://evil.example"},
    )
    assert untrusted_origin.status_code == 403

    untrusted_referer = client.post(
        url,
        headers={
            CSRF_HEADER_NAME: csrf_token,
            "Referer": "https://evil.example/form",
        },
    )
    assert untrusted_referer.status_code == 403

    assert verify_csrf_token(csrf_token, session_token, encryption_key)


def test_custom_create_app_settings_and_prefix() -> None:
    custom_settings = Settings(
        APP_NAME="CustomVanta",
        APP_VERSION="2.5.0",
        API_V1_PREFIX="/api/v2",
        CORS_ORIGINS=["https://app.customvanta.dev"],
        DATABASE_URL="mysql+pymysql://test_user:test_pass@localhost:3306/test_codevanta",
    )
    custom_app = create_app(custom_settings)
    custom_client = TestClient(custom_app, raise_server_exceptions=False)

    root_resp = custom_client.get("/")
    assert root_resp.status_code == 200
    assert root_resp.json()["message"] == "Welcome to CustomVanta API"
    assert root_resp.json()["data"]["version"] == "2.5.0"

    v2_health = custom_client.get("/api/v2/health")
    assert v2_health.status_code == 200
    assert v2_health.json()["data"]["service"] == "CustomVanta API"
    assert v2_health.json()["message"] == "CustomVanta backend is running"

    v1_health = custom_client.get("/api/v1/health")
    assert v1_health.status_code == 404
