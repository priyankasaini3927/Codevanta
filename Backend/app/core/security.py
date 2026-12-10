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


def generate_csrf_token() -> str:
    """Generate a random CSRF token."""
    return secrets.token_urlsafe(32)


def _get_fernet(encryption_key: str) -> Fernet:
    if not encryption_key:
        raise ValueError("Token encryption key is not configured.")
    try:
        return Fernet(encryption_key.encode("utf-8"))
    except (TypeError, ValueError) as exc:
        raise ValueError("Invalid token encryption key format.") from exc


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
