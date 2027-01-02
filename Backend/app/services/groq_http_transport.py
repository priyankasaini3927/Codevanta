"""Synchronous HTTP transport for the Groq chat-completion endpoint.

The transport owns one ``httpx.Client`` with an explicit, deterministic
lifecycle. The endpoint is fixed to Groq's official API; no arbitrary URL can
be supplied by callers or settings. This layer performs no response parsing or
prompt construction; it applies explicit, bounded retries to transient
transport failures and retryable HTTP statuses, and still returns raw
``httpx.Response`` objects to the caller.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from types import TracebackType
from typing import Any, Self

import httpx
from pydantic import SecretStr

from app.core.analysis_config import GROQ_API_BASE_URL, AIProviderConfig
from app.core.config import MAX_ANALYSIS_PROVIDER_RETRIES
from app.core.logging import get_logger
from app.services.ai_provider import AIProviderError

logger = get_logger(__name__)

GROQ_CHAT_COMPLETIONS_URL = f"{GROQ_API_BASE_URL.rstrip('/')}/chat/completions"

# Chat completions are non-idempotent POST requests: a request may have reached
# Groq and consumed tokens even when the client sees a transport failure. Retry
# only pre-execution failures where the request was never handed to the upstream
# server. Read/Write errors and timeouts, RemoteProtocolError, and all other
# httpx.HTTPError subclasses are ambiguous or permanent and fail immediately.
_RETRYABLE_TRANSPORT_ERRORS = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.PoolTimeout,
)
# 429 is an explicit rate-limit rejection before accepted inference. Every
# other status - including ambiguous gateway/server errors such as 408, 500,
# 502, 503, and 504 - is returned raw without retry, because a non-idempotent
# POST may already have been processed upstream.
_RETRYABLE_STATUS_CODES = frozenset({429})

_BACKOFF_BASE_SECONDS = 0.5
_MAX_BACKOFF_SECONDS = 8.0
_MAX_RETRY_AFTER_SECONDS = 30.0
_MAX_RETRY_AFTER_DIGITS = 10


def _parse_retry_after(value: str | None) -> float | None:
    """Return a bounded delay from an HTTP-date-free delta-seconds header."""

    if value is None:
        return None
    stripped = value.strip()
    if (
        not stripped
        or len(stripped) > _MAX_RETRY_AFTER_DIGITS
        or not stripped.isascii()
        or not stripped.isdigit()
    ):
        return None
    return min(float(int(stripped)), _MAX_RETRY_AFTER_SECONDS)


def _backoff_delay(attempt: int) -> float:
    """Return bounded exponential backoff for a zero-based retry attempt."""

    return min(
        _BACKOFF_BASE_SECONDS * (2 ** min(attempt, 4)),
        _MAX_BACKOFF_SECONDS,
    )


def _retry_delay(headers: Mapping[str, str], attempt: int) -> float:
    retry_after = _parse_retry_after(headers.get("Retry-After"))
    if retry_after is not None:
        return retry_after
    return _backoff_delay(attempt)


class GroqHttpTransport:
    """Own an HTTPX client for authenticated Groq chat-completion requests."""

    def __init__(
        self,
        config: AIProviderConfig,
        http_client_factory: Callable[[], httpx.Client] | None = None,
        *,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self._validate_config(config)
        if sleep is not None and not callable(sleep):
            raise TypeError("sleep must be callable")
        self._config = config
        self._timeout = httpx.Timeout(config.timeout_seconds)
        self._sleep: Callable[[float], None] = (
            sleep if sleep is not None else time.sleep
        )
        factory = http_client_factory or self._create_http_client
        self._client: httpx.Client | None = factory()
        if not isinstance(self._client, httpx.Client):
            raise TypeError("http_client_factory must return an httpx.Client")
        self._closed = False

    @staticmethod
    def _validate_config(config: AIProviderConfig) -> None:
        if not isinstance(config, AIProviderConfig):
            raise TypeError("config must be AIProviderConfig")
        if config.provider_name != "groq":
            raise ValueError("Groq transport requires the groq provider")
        if not isinstance(config.groq_api_key, SecretStr):
            raise TypeError("Groq transport requires a SecretStr API key")
        if config.timeout_seconds <= 0:
            raise ValueError("Groq transport requires a positive timeout")
        if (
            not isinstance(config.max_retries, int)
            or isinstance(config.max_retries, bool)
            or config.max_retries < 0
            or config.max_retries > MAX_ANALYSIS_PROVIDER_RETRIES
        ):
            raise ValueError(
                "Groq transport requires max_retries between 0 and "
                f"{MAX_ANALYSIS_PROVIDER_RETRIES}"
            )

        api_key = config.groq_api_key.get_secret_value().strip()
        if not api_key:
            raise ValueError("Groq transport requires a non-empty API key")
        if any(ord(character) < 32 or ord(character) == 127 for character in api_key):
            raise ValueError("Groq transport requires a valid API key")

    def _create_http_client(self) -> httpx.Client:
        return httpx.Client(
            timeout=self._timeout,
            follow_redirects=False,
            trust_env=False,
        )

    @property
    def is_closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        """Deterministically release the owned HTTPX client."""

        if self._client is not None and not self._closed:
            self._client.close()
            self._closed = True

    def __enter__(self) -> Self:
        if self._closed:
            raise RuntimeError("Groq HTTP transport is closed")
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def __repr__(self) -> str:
        return (
            f"GroqHttpTransport(url={GROQ_CHAT_COMPLETIONS_URL!r}, "
            f"closed={self._closed})"
        )

    @staticmethod
    def _validate_json_payload(payload: object) -> None:
        if not isinstance(payload, Mapping):
            raise TypeError("chat completion payload must be a JSON object")
        try:
            json.dumps(payload, allow_nan=False)
        except (TypeError, ValueError):
            # Never chain payload values into an error message; prompts may be
            # present in the payload and must not be echoed.
            raise ValueError(
                "chat completion payload must be JSON-compatible"
            ) from None

    def post_chat_completion(self, payload: Mapping[str, Any]) -> httpx.Response:
        """Submit a JSON chat-completion request and return the raw HTTPX response."""

        if self._closed or self._client is None:
            raise RuntimeError("Groq HTTP transport is closed")
        self._validate_json_payload(payload)
        headers = {
            "Authorization": (
                f"Bearer {self._config.groq_api_key.get_secret_value().strip()}"
            ),
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        max_attempts = self._config.max_retries + 1
        for attempt in range(max_attempts):
            try:
                response = self._client.post(
                    GROQ_CHAT_COMPLETIONS_URL,
                    json=dict(payload),
                    headers=headers,
                    timeout=self._timeout,
                )
            except httpx.HTTPError as exc:
                logger.warning("Groq transport request failed: %s", type(exc).__name__)
                if (
                    isinstance(exc, _RETRYABLE_TRANSPORT_ERRORS)
                    and attempt < self._config.max_retries
                ):
                    self._sleep(_backoff_delay(attempt))
                    continue
                raise AIProviderError() from None

            if response.status_code in _RETRYABLE_STATUS_CODES:
                if attempt < self._config.max_retries:
                    self._sleep(_retry_delay(response.headers, attempt))
                    continue
                logger.warning("Groq transport retries exhausted: retryable_status")
            return response
        raise AIProviderError() from None


__all__ = ["GROQ_CHAT_COMPLETIONS_URL", "GroqHttpTransport"]
