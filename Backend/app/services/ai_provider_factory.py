"""Factory selecting the configured AI provider implementation.

Construction is side-effect-free: selecting ``noop`` never reads credentials or
creates an HTTP client, and selecting ``groq`` does not open a connection until
``complete_json`` is called.
"""

from __future__ import annotations

from app.core.analysis_config import AIProviderConfig
from app.services.ai_provider import AIProvider, NoopProvider
from app.services.groq_provider import GroqProvider, TransportFactory


def build_ai_provider(
    config: AIProviderConfig,
    *,
    transport_factory: TransportFactory | None = None,
) -> AIProvider:
    """Return the provider selected by ``config.provider_name``."""

    if not isinstance(config, AIProviderConfig):
        raise TypeError("config must be AIProviderConfig")
    if config.provider_name == "noop":
        return NoopProvider()
    if config.provider_name == "groq":
        return GroqProvider(config, transport_factory=transport_factory)
    raise ValueError("unsupported AI provider")


__all__ = ["build_ai_provider"]
