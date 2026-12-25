import base64
import hashlib
import hmac
import secrets

from cryptography.fernet import Fernet, InvalidToken


def hash_token(raw_token: str) -> str:
    """Return the SHA-256 hex digest of a raw token."""
    if not raw_token:
        raise ValueError("Token must not be empty.")
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def verify_token_hash(raw_token: str, expected_hash: str) -> bool:
    """Compare a raw token against a stored SHA-256 hex digest in constant time."""
    if not raw_token or not expected_hash:
        return False
    actual_hash = hash_token(raw_token)
    return hmac.compare_digest(actual_hash, expected_hash)


def generate_oauth_state() -> tuple[str, str]:
    """Generate a random OAuth state and its SHA-256 hash."""
    raw_state = secrets.token_urlsafe(32)
    return raw_state, hash_token(raw_state)


def generate_pkce_pair() -> tuple[str, str]:
    """Generate an RFC 7636 PKCE (code_verifier, S256 code_challenge) pair."""
    code_verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    code_challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return code_verifier, code_challenge


def generate_session_token() -> tuple[str, str]:
    """Generate a random opaque session token and its SHA-256 hash."""
    raw_token = secrets.token_urlsafe(32)
    return raw_token, hash_token(raw_token)


def generate_csrf_token(session_token: str, encryption_key: str) -> str:
    """Create a random, HMAC-authenticated CSRF token bound to one session."""
    if not isinstance(session_token, str) or not session_token:
        raise ValueError("Session token must not be empty.")
    nonce = secrets.token_urlsafe(32)
    signature = _csrf_signature(nonce, session_token, encryption_key)
    return f"v1.{nonce}.{signature}"


def verify_csrf_token(token: str, session_token: str, encryption_key: str) -> bool:
    """Verify token syntax, signature, and binding to the supplied session."""
    if (
        not isinstance(token, str)
        or not isinstance(session_token, str)
        or not session_token
    ):
        return False
    parts = token.split(".")
    if len(parts) != 3:
        return False
    version, nonce, signature = parts
    if (
        version != "v1"
        or len(nonce) != 43
        or any(
            character
            not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
            for character in nonce
        )
        or len(signature) != 64
        or any(character not in "0123456789abcdef" for character in signature)
    ):
        return False
    try:
        expected_signature = _csrf_signature(nonce, session_token, encryption_key)
    except (TypeError, UnicodeError, ValueError):
        return False
    return hmac.compare_digest(signature, expected_signature)


def verify_github_webhook_signature(
    body: bytes, signature_header: str, secret: str
) -> bool:
    """Verify a GitHub X-Hub-Signature-256 header over the exact raw body.

    Constant-time comparison; malformed headers or a missing secret fail
    closed. Neither the secret nor the expected signature is exposed.
    """
    if (
        not isinstance(body, (bytes, bytearray))
        or not secret
        or not isinstance(secret, str)
    ):
        return False
    if not isinstance(signature_header, str) or not signature_header.startswith(
        "sha256="
    ):
        return False
    provided = signature_header[len("sha256=") :]
    if len(provided) != 64 or any(c not in "0123456789abcdefABCDEF" for c in provided):
        return False
    expected = hmac.new(secret.encode("utf-8"), bytes(body), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, provided.lower())


def _get_fernet(encryption_key: str) -> Fernet:
    if not isinstance(encryption_key, str) or not encryption_key:
        raise ValueError("Token encryption key is not configured.")
    try:
        return Fernet(encryption_key.encode("utf-8"))
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError("Invalid token encryption key format.") from exc


def validate_encryption_key(encryption_key: str) -> None:
    """Validate Fernet key format without returning or logging key material."""
    _get_fernet(encryption_key)


def _csrf_signature(nonce: str, session_token: str, encryption_key: str) -> str:
    validate_encryption_key(encryption_key)
    try:
        master_key = base64.urlsafe_b64decode(encryption_key.encode("ascii"))
    except (AttributeError, UnicodeError, ValueError) as exc:
        raise ValueError("Invalid token encryption key format.") from exc

    signing_key = hmac.new(
        master_key,
        b"Codevanta:derived-key:csrf-signing:v1",
        hashlib.sha256,
    ).digest()
    message = (
        b"Codevanta:csrf-token:v1\x00"
        + session_token.encode("utf-8")
        + b"\x00"
        + nonce.encode("ascii")
    )
    return hmac.new(signing_key, message, hashlib.sha256).hexdigest()


def encrypt_token(plaintext: str, encryption_key: str) -> str:
    """Encrypt a sensitive token for at-rest storage."""
    if not plaintext:
        raise ValueError("Token plaintext must not be empty.")
    fernet = _get_fernet(encryption_key)
    return fernet.encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt_token(ciphertext: str, encryption_key: str) -> str:
    """Decrypt a stored token without exposing secret material on failure."""
    if not ciphertext:
        raise ValueError("Encrypted token must not be empty.")
    fernet = _get_fernet(encryption_key)
    try:
        return fernet.decrypt(ciphertext.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("Invalid or corrupted encrypted token.") from exc
