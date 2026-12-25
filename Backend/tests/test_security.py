import base64
import hashlib
import re

import pytest
from cryptography.fernet import Fernet
from pydantic import ValidationError

from app.core.config import Settings
from app.core.security import (
    decrypt_token,
    encrypt_token,
    generate_csrf_token,
    generate_oauth_state,
    generate_pkce_pair,
    generate_session_token,
    hash_token,
    verify_csrf_token,
    verify_token_hash,
)


def test_oauth_state_generation_and_hashing() -> None:
    raw_1, hash_1 = generate_oauth_state()
    raw_2, hash_2 = generate_oauth_state()

    assert raw_1 != raw_2
    assert hash_1 != hash_2
    assert raw_1 != hash_1
    assert len(hash_1) == 64
    assert verify_token_hash(raw_1, hash_1) is True
    assert verify_token_hash(raw_2, hash_1) is False
    assert verify_token_hash("", hash_1) is False


def test_pkce_s256_pair_generation() -> None:
    verifier, challenge = generate_pkce_pair()

    assert 43 <= len(verifier) <= 128
    assert re.fullmatch(r"[A-Za-z0-9\-._~]+", verifier)

    expected_challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    assert challenge == expected_challenge
    assert "=" not in challenge


def test_session_token_generation_and_hashing() -> None:
    raw_1, hash_1 = generate_session_token()
    raw_2, _ = generate_session_token()

    assert raw_1 != raw_2
    assert raw_1 != hash_1
    assert hash_token(raw_1) == hash_1
    assert verify_token_hash(raw_1, hash_1) is True
    assert verify_token_hash("wrong-token", hash_1) is False


def test_csrf_token_generation_and_session_binding() -> None:
    key = Fernet.generate_key().decode("utf-8")
    session_token = "session-secret-for-tests"
    token_1 = generate_csrf_token(session_token, key)
    token_2 = generate_csrf_token(session_token, key)

    assert token_1 != token_2
    assert verify_csrf_token(token_1, session_token, key)
    assert verify_csrf_token(token_2, session_token, key)


def test_csrf_token_rejects_invalid_signature_or_other_session() -> None:
    key = Fernet.generate_key().decode("utf-8")
    token = generate_csrf_token("session-one", key)
    version, nonce, signature = token.split(".")
    tampered = (
        f"{version}.{nonce}.{('0' if signature[0] != '0' else '1')}{signature[1:]}"
    )

    assert not verify_csrf_token(tampered, "session-one", key)
    assert not verify_csrf_token(token, "session-two", key)
    assert not verify_csrf_token("malformed", "session-one", key)


def test_token_encryption_roundtrip_and_errors() -> None:
    key = Fernet.generate_key().decode("utf-8")
    other_key = Fernet.generate_key().decode("utf-8")
    secret = "ghu_example_super_secret_token_12345"

    encrypted = encrypt_token(secret, key)
    assert encrypted != secret
    assert secret not in encrypted
    assert decrypt_token(encrypted, key) == secret

    with pytest.raises(ValueError) as wrong_key_exc:
        decrypt_token(encrypted, other_key)
    assert secret not in str(wrong_key_exc.value)
    assert other_key not in str(wrong_key_exc.value)

    with pytest.raises(ValueError):
        encrypt_token(secret, "")

    with pytest.raises(ValueError):
        encrypt_token(secret, "not-a-valid-fernet-key")

    with pytest.raises(ValueError):
        decrypt_token("corrupted-ciphertext", key)


def test_auth_and_session_settings_defaults_and_production_secure() -> None:
    dev_settings = Settings(
        APP_ENV="development",
        DATABASE_URL="mysql+pymysql://test_user:test_pass@localhost:3306/test_codevanta",
    )
    assert dev_settings.SESSION_COOKIE_NAME == "codevanta_session"
    assert dev_settings.SESSION_EXPIRE_MINUTES == 10080
    assert dev_settings.SESSION_COOKIE_SAMESITE == "lax"
    assert dev_settings.effective_session_cookie_secure is False
    assert dev_settings.effective_session_cookie_httponly is True

    prod_settings = Settings(
        APP_ENV="production",
        SESSION_COOKIE_SECURE=False,
        SESSION_COOKIE_HTTPONLY=False,
        DATABASE_URL="mysql+pymysql://test_user:test_pass@localhost:3306/test_codevanta",
    )
    assert prod_settings.effective_session_cookie_secure is True
    assert prod_settings.effective_session_cookie_httponly is True


def test_cors_origins_accepts_json_list_settings_value() -> None:
    settings = Settings(
        CORS_ORIGINS='["https://app.example.test", "http://localhost:5173"]',
        DATABASE_URL="mysql+pymysql://test_user:***@localhost:3306/test_codevanta",
    )

    assert settings.CORS_ORIGINS == [
        "https://app.example.test",
        "http://localhost:5173",
    ]


def test_cors_origins_accepts_comma_separated_settings_value() -> None:
    settings = Settings(
        CORS_ORIGINS="http://localhost:5173,http://127.0.0.1:5173",
        DATABASE_URL="mysql+pymysql://test_user:test_pass@localhost:3306/test_codevanta",
    )

    assert settings.CORS_ORIGINS == [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]


@pytest.mark.parametrize(
    "origins",
    [
        "*",
        "https://*",
        "https://*.example.test",
        "https://user@example.test",
        "https://example.test:invalid",
        "https://example.test/path",
        "https://example.test?",
        "https://example.test#",
        "ftp://app.example.test",
        "not-a-url",
    ],
)
def test_cors_origins_reject_wildcard_and_malformed_values(origins: str) -> None:
    with pytest.raises(ValidationError):
        Settings(
            CORS_ORIGINS=origins,
            DATABASE_URL="mysql+pymysql://test_user:test_pass@localhost:3306/test_codevanta",
        )


def test_cookie_none_requires_secure_and_fernet_key_validation() -> None:
    with pytest.raises(ValidationError):
        Settings(
            SESSION_COOKIE_SAMESITE="none",
            SESSION_COOKIE_SECURE=False,
            DATABASE_URL="mysql+pymysql://test_user:test_pass@localhost:3306/test_codevanta",
        )

    with pytest.raises(ValidationError):
        Settings(
            TOKEN_ENCRYPTION_KEY="malformed-key",
            DATABASE_URL="mysql+pymysql://test_user:test_pass@localhost:3306/test_codevanta",
        )

    valid_settings = Settings(
        TOKEN_ENCRYPTION_KEY=Fernet.generate_key().decode("utf-8"),
        DATABASE_URL="mysql+pymysql://test_user:test_pass@localhost:3306/test_codevanta",
    )
    assert valid_settings.TOKEN_ENCRYPTION_KEY
