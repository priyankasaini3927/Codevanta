"""Provider-agnostic AI interface with a mandatory noop implementation.

No hosted or local HTTP provider is enabled in the Day 7 MVP. The noop provider
intentionally skips prompt/context work entirely.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TypeVar

from app.core.analysis_config import AIProviderConfig
from app.core.exceptions import AppException
from app.schemas.analysis import (
    BoundedAnalysisInput,
    PromptContext,
    ProviderFindingsEnvelope,
    ProviderResult,
    RawFinding,
)

TEnvelope = TypeVar("TEnvelope", bound=ProviderFindingsEnvelope)


class AIProviderError(AppException):
    """Safe exception for an unavailable or invalid AI provider."""

    status_code = 502
    code = "provider_unavailable"
    message = "The configured AI provider is unavailable."


class AIProvider(ABC):
    """Minimal interface implemented by current and future providers."""

    name: str
    requires_context: bool = True
    model: str = ""

    @abstractmethod
    def complete_json(
        self,
        context: PromptContext | None,
        response_model: type[TEnvelope],
        limits: AIProviderConfig,
    ) -> ProviderResult:
        """Return candidate findings using a strict JSON response schema."""


class NoopProvider(AIProvider):
    """Disabled provider that performs no context or prompt construction."""

    name = "noop"
    model = "noop"
    requires_context = False

    def complete_json(
        self,
        context: PromptContext | None,
        response_model: type[TEnvelope],
        limits: AIProviderConfig,
    ) -> ProviderResult:
        return ProviderResult(
            provider_name=self.name,
            provider_model=self.model,
            candidates=[],
            warnings=[],
            unavailable=False,
            prompt_count=0,
            prompt_tokens_estimate=0,
            output_tokens_estimate=0,
        )


def build_minimal_context(
    input_data: BoundedAnalysisInput,
    raw_findings: list[RawFinding],
) -> PromptContext:
    """Build a bounded context only for providers that require one.

    The noop provider never calls this function. It contains identifiers and
    paths only; no repository source text is included.
    """

    return PromptContext(
        repository_id=input_data.repository_id,
        commit_sha=input_data.commit_sha,
        file_paths=[
            file.file_path
            for file in input_data.files
            if file.understanding.parse_status == "parsed"
        ][:250],
        raw_finding_count=len(raw_findings),
    )


__all__ = [
    "AIProvider",
    "AIProviderError",
    "NoopProvider",
    "build_minimal_context",
]
