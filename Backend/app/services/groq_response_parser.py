"""Strict parsing of successful Groq Chat Completions responses into provider results.

This module is separate from the HTTP transport: the transport owns the
``httpx.Client`` and returns a raw ``httpx.Response``, while this parser
extracts the assistant's JSON content, validates it against
``ProviderFindingsEnvelope``, and converts it into the provider contract.
Rejections are logged only by a fixed reason token and raised as the fixed,
safe ``AIProviderError`` so response bodies, prompts, source code, and
credentials never appear in logs or exception chains.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, NoReturn

import httpx
from pydantic import ValidationError

from app.core.logging import get_logger
from app.schemas.analysis import (
    ProviderFindingsEnvelope,
    ProviderResult,
    RawFinding,
)
from app.services.ai_provider import AIProviderError

logger = get_logger(__name__)

_PROVIDER_NAME = "groq"
_ACCEPTED_FINISH_REASON = "stop"


def _reject(reason: str) -> NoReturn:
    logger.warning("Groq structured response rejected: %s", reason)
    # Suppress the original exception chain: JSONDecodeError and
    # ValidationError messages can echo response content or source snippets.
    raise AIProviderError() from None


def _decode_json(raw: bytes | str, reason: str) -> Any:
    try:
        return json.loads(raw)
    except ValueError:
        _reject(reason)


def _extract_content(response_body: Any) -> str:
    if not isinstance(response_body, Mapping):
        _reject("unexpected_response_type")

    choices = response_body.get("choices")
    if not isinstance(choices, list) or not choices:
        _reject("missing_choices")
    # Groq requires n == 1 for chat completions; never pick arbitrarily.
    if len(choices) != 1:
        _reject("unexpected_choice_count")

    choice = choices[0]
    if not isinstance(choice, Mapping):
        _reject("unexpected_choice_type")

    # Documented Groq finish_reason values: stop, length, tool_calls,
    # function_call (deprecated). Only a natural stop yields complete JSON.
    if choice.get("finish_reason") != _ACCEPTED_FINISH_REASON:
        _reject("unexpected_finish_reason")

    message = choice.get("message")
    if not isinstance(message, Mapping):
        _reject("missing_message")

    # Groq's ChatCompletionResponseMessage defines role as the literal "assistant".
    if message.get("role") != "assistant":
        _reject("unexpected_role")

    # Documented in Groq's OpenAPI schema as a safety refusal generated
    # instead of content; null when the model did not refuse.
    if message.get("refusal") is not None:
        _reject("refusal")

    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        _reject("missing_content")
    return content


def parse_groq_findings_response(
    response: httpx.Response,
    *,
    provider_model: str = "",
) -> ProviderResult:
    """Parse and validate one successful Groq chat-completion response.

    Returns a provider-agnostic ``ProviderResult`` containing validated
    ``RawFinding`` candidates with ``source="ai"``. The ``httpx.Response`` is
    read but never modified. All malformed or schema-invalid responses raise
    the fixed safe ``AIProviderError``.
    """

    if not isinstance(response, httpx.Response):
        _reject("unexpected_response_type")
    if not response.is_success:
        _reject("unsuccessful_response")

    response_body = _decode_json(response.content, "malformed_json")
    content = _extract_content(response_body)
    parsed = _decode_json(content, "malformed_json")
    if not isinstance(parsed, Mapping):
        _reject("unexpected_content_type")

    try:
        envelope = ProviderFindingsEnvelope.model_validate(parsed)
        candidates = [
            RawFinding.model_validate(candidate.model_dump())
            for candidate in envelope.findings
        ]
        return ProviderResult(
            provider_name=_PROVIDER_NAME,
            provider_model=provider_model,
            candidates=candidates,
        )
    except ValidationError:
        _reject("invalid_schema")


__all__ = ["parse_groq_findings_response"]
