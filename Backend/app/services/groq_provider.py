"""Groq adapter implementing the provider-agnostic ``AIProvider`` interface.

Each ``complete_json`` call deterministically owns one fresh
``GroqHttpTransport`` through its context-manager lifecycle, builds the prompt
and strict response format from an already sanitized ``PromptContext``, and
hands the raw ``httpx.Response`` unchanged to the structured response parser.
No credentials, prompts, payloads, or response bodies are logged.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

from app.core.analysis_config import AIProviderConfig
from app.core.logging import get_logger
from app.schemas.analysis import (
    PromptContext,
    ProviderFindingsEnvelope,
    ProviderResult,
)
from app.services.ai_provider import AIProvider, AIProviderError
from app.services.groq_http_transport import GroqHttpTransport
from app.services.groq_prompt_contract import build_groq_prompt_contract
from app.services.groq_response_parser import parse_groq_findings_response

logger = get_logger(__name__)

TEnvelope = TypeVar("TEnvelope", bound=ProviderFindingsEnvelope)
TransportFactory = Callable[[AIProviderConfig], GroqHttpTransport]


class GroqProvider(AIProvider):
    """Context-consuming Groq chat-completion provider with per-call transport."""

    name = "groq"
    requires_context = True

    def __init__(
        self,
        config: AIProviderConfig,
        *,
        transport_factory: TransportFactory | None = None,
    ) -> None:
        if not isinstance(config, AIProviderConfig):
            raise TypeError("config must be AIProviderConfig")
        if config.provider_name != "groq":
            raise ValueError("GroqProvider requires the groq provider")

        self._config = config
        self.model = config.groq_model
        self._transport_factory: TransportFactory = (
            transport_factory or GroqHttpTransport
        )

    def complete_json(
        self,
        context: PromptContext | None,
        response_model: type[TEnvelope],
        limits: AIProviderConfig,
    ) -> ProviderResult:
        """Build one strict Groq request and parse its raw response."""

        if not isinstance(context, PromptContext):
            logger.warning("Groq provider rejected: invalid_context")
            raise AIProviderError() from None

        if (
            not isinstance(response_model, type)
            or response_model is not ProviderFindingsEnvelope
        ):
            logger.warning("Groq provider rejected: invalid_response_model")
            raise AIProviderError() from None

        if not isinstance(limits, AIProviderConfig):
            raise TypeError("limits must be AIProviderConfig")

        contract = build_groq_prompt_contract(
            context, response_model=ProviderFindingsEnvelope
        )
        payload = {
            "model": self.model,
            "messages": contract["messages"],
            "response_format": contract["response_format"],
            "temperature": 0,
            "n": 1,
        }

        with self._transport_factory(self._config) as transport:
            response = transport.post_chat_completion(payload)
            return parse_groq_findings_response(response, provider_model=self.model)


__all__ = ["GroqProvider", "TransportFactory"]
