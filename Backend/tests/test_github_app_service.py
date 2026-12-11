import base64
import json
import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from app.core.config import Settings
from app.core.exceptions import GitHubAppConfigurationError, GitHubAppProviderError
from app.services.github_app_service import GitHubAppService, InstallationAccessToken


def write_private_key(tmp_path) -> tuple[str, rsa.RSAPrivateKey]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    key_path = tmp_path / "test-github-app.pem"
    key_path.write_bytes(pem)
    return str(key_path), private_key


def make_settings(key_path: str, *, app_id: str = "12345", api_base: str = "https://api.github.com") -> Settings:
    return Settings(
        GITHUB_APP_ID=app_id,
        GITHUB_APP_PRIVATE_KEY_PATH=key_path,
        GITHUB_APP_WEBHOOK_SECRET="test-webhook-secret",
        GITHUB_API_BASE_URL=api_base,
        GITHUB_API_VERSION="2022-11-28",
        DATABASE_URL="mysql+pymysql://test_user:***@localhost:3306/test_codevanta",
    )


def decode_jwt_part(part: str) -> dict:
    padded = part + "=" * (-len(part) % 4)
    return json.loads(base64.urlsafe_b64decode(padded))


def test_app_jwt_has_github_claims_and_valid_rs256_signature(tmp_path) -> None:
    key_path, private_key = write_private_key(tmp_path)
    service = GitHubAppService(make_settings(key_path))

    app_jwt = service.create_app_jwt()
    header_part, payload_part, signature_part = app_jwt.split(".")
    header = decode_jwt_part(header_part)
    claims = decode_jwt_part(payload_part)
    signature = base64.urlsafe_b64decode(
        signature_part + "=" * (-len(signature_part) % 4)
    )

    private_key.public_key().verify(
        signature,
        f"{header_part}.{payload_part}".encode("ascii"),
        padding.PKCS1v15(),
        hashes.SHA256(),
    )
    now = int(time.time())
    assert header == {"alg": "RS256", "typ": "JWT"}
    assert claims["iss"] == "12345"
    assert now - 65 <= claims["iat"] <= now - 55
    assert now < claims["exp"] <= now + 600
    assert claims["exp"] - claims["iat"] <= 600


@pytest.mark.parametrize("key_contents", [None, b"not-a-private-key"])
def test_app_jwt_rejects_missing_or_invalid_private_key(tmp_path, key_contents) -> None:
    missing_path = tmp_path / "missing.pem"
    if key_contents is not None:
        missing_path.write_bytes(key_contents)
    service = GitHubAppService(make_settings(str(missing_path)))

    with pytest.raises(GitHubAppConfigurationError) as error:
        service.create_app_jwt()

    assert str(missing_path) not in str(error.value)
    assert "PRIVATE KEY" not in str(error.value)


def test_app_jwt_requires_app_id_and_key_path(tmp_path) -> None:
    service = GitHubAppService(make_settings("", app_id=""))

    with pytest.raises(GitHubAppConfigurationError):
        service.create_app_jwt()


@pytest.fixture
def valid_token_payload() -> dict:
    expires_at = (datetime.now(UTC) + timedelta(minutes=55)).isoformat().replace("+00:00", "Z")
    return {"token": "ghs-test-installation-token", "expires_at": expires_at}


def test_installation_token_exchange_returns_ephemeral_typed_credentials(
    tmp_path, valid_token_payload
) -> None:
    key_path, private_key = write_private_key(tmp_path)
    requests: list[httpx.Request] = []

    def github(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        authorization = request.headers["authorization"]
        assert authorization.startswith("Bearer ")
        jwt_parts = authorization.removeprefix("Bearer ").split(".")
        assert len(jwt_parts) == 3
        header_part, payload_part, signature_part = jwt_parts
        signature = base64.urlsafe_b64decode(
            signature_part + "=" * (-len(signature_part) % 4)
        )
        private_key.public_key().verify(
            signature,
            f"{header_part}.{payload_part}".encode("ascii"),
            padding.PKCS1v15(),
            hashes.SHA256(),
        )
        return httpx.Response(201, json=valid_token_payload)

    transport = httpx.MockTransport(github)
    service = GitHubAppService(
        make_settings(key_path),
        http_client_factory=lambda: httpx.Client(
            transport=transport,
            timeout=httpx.Timeout(1.0),
            follow_redirects=True,
        ),
    )

    credentials = service.create_installation_token(9876)

    assert isinstance(credentials, InstallationAccessToken)
    assert credentials.access_token == "ghs-test-installation-token"
    assert "ghs-test-installation-token" not in repr(credentials)
    assert credentials.expires_at > datetime.now(UTC)
    assert len(requests) == 1
    request = requests[0]
    assert request.method == "POST"
    assert request.url.path == "/app/installations/9876/access_tokens"
    assert request.headers["accept"] == "application/vnd.github+json"
    assert request.headers["x-github-api-version"] == "2022-11-28"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"token": "", "expires_at": "2030-01-01T00:00:00Z"},
        {"token": "ghs-test", "expires_at": "not-a-date"},
        {"token": "ghs-test", "expires_at": "2000-01-01T00:00:00Z"},
        {"token": "ghs-test", "expires_at": "2030-01-01T00:00:00"},
    ],
)
def test_installation_token_exchange_rejects_invalid_provider_response(
    tmp_path, payload
) -> None:
    key_path, _ = write_private_key(tmp_path)
    service = GitHubAppService(
        make_settings(key_path),
        http_client_factory=lambda: httpx.Client(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(201, json=payload)
            ),
            timeout=httpx.Timeout(1.0),
            follow_redirects=False,
        ),
    )

    with pytest.raises(GitHubAppProviderError):
        service.create_installation_token(123)


@pytest.mark.parametrize("installation_id", [0, -1, True, "123"])
def test_installation_token_exchange_rejects_invalid_installation_id(
    tmp_path, installation_id
) -> None:
    key_path, _ = write_private_key(tmp_path)
    service = GitHubAppService(make_settings(key_path))

    with pytest.raises(ValueError):
        service.create_installation_token(installation_id)


def test_installation_token_exchange_handles_http_errors_without_leaking_credentials(
    tmp_path, caplog
) -> None:
    key_path, _ = write_private_key(tmp_path)
    provider_token_marker = "ghs-provider-error-marker-not-for-logs"
    captured_jwt: list[str] = []

    def github(request: httpx.Request) -> httpx.Response:
        captured_jwt.append(request.headers["authorization"].removeprefix("Bearer "))
        return httpx.Response(
            500,
            text=f"provider error includes {provider_token_marker} {captured_jwt[-1]}",
        )

    service = GitHubAppService(
        make_settings(key_path),
        http_client_factory=lambda: httpx.Client(
            transport=httpx.MockTransport(github),
            timeout=httpx.Timeout(1.0),
            follow_redirects=False,
        ),
    )

    with pytest.raises(GitHubAppProviderError) as error:
        service.create_installation_token(123)

    assert provider_token_marker not in str(error.value)
    assert captured_jwt[0] not in str(error.value)
    assert provider_token_marker not in caplog.text
    assert captured_jwt[0] not in caplog.text


def test_installation_token_exchange_handles_timeout(tmp_path) -> None:
    key_path, _ = write_private_key(tmp_path)

    def github(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("request timed out", request=request)

    service = GitHubAppService(
        make_settings(key_path),
        http_client_factory=lambda: httpx.Client(
            transport=httpx.MockTransport(github),
            timeout=httpx.Timeout(0.1),
            follow_redirects=False,
        ),
    )

    with pytest.raises(GitHubAppProviderError):
        service.create_installation_token(123)


def test_installation_token_exchange_does_not_follow_redirects(tmp_path) -> None:
    key_path, _ = write_private_key(tmp_path)
    requests: list[httpx.Request] = []

    def github(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(302, headers={"Location": "https://evil.example/token"})

    service = GitHubAppService(
        make_settings(key_path),
        http_client_factory=lambda: httpx.Client(
            transport=httpx.MockTransport(github),
            timeout=httpx.Timeout(1.0),
            follow_redirects=True,
        ),
    )

    with pytest.raises(GitHubAppProviderError):
        service.create_installation_token(123)

    assert len(requests) == 1
    assert requests[0].url.host == "api.github.com"
