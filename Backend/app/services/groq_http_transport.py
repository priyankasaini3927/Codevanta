"""Synchronous HTTP transport for the Groq chat-completion endpoint.

The transport owns one ``httpx.Client`` with an explicit, deterministic
lifecycle. The endpoint is fixed to Groq's official API; no arbitrary URL can
be supplied by callers or settings. This layer performs no response parsing,
prompt construction, or retries.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from types import TracebackType
from typing import Any, Self

import httpx
from pydantic import SecretStr

from app.core.analysis_config import GROQ_API_BASE_URL, AIProviderConfig
from app.core.logging import get_logger
from app.services.ai_provider import AIProviderError

logger = get_logger(__name__)

GROQ_CHAT_COMPLETIONS_URL = f"{GROQ_API_BASE_URL.rstrip('/')}/chat/completions"


class GroqHttpTransport:
    """Own an HTTPX client for authenticated Groq chat-completion requests."""

    def __init__(
        self,
        config: AIProviderConfig,
        http_client_factory: Callable[[], httpx.Client] | None = None,
    ) -> None:
        self._validate_config(config)
        self._config = config
        self._timeout = httpx.Timeout(config.timeout_seconds)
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
        try:
            return self._client.post(
                GROQ_CHAT_COMPLETIONS_URL,
                json=dict(payload),
                headers=headers,
                timeout=self._timeout,
            )
        except httpx.HTTPError as exc:
            logger.warning("Groq transport request failed: %s", type(exc).__name__)
            raise AIProviderError() from None


__all__ = ["GROQ_CHAT_COMPLETIONS_URL", "GroqHttpTransport"]
