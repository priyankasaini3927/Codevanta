"""Validated configuration for the Day 7 analysis engine."""

from __future__ import annotations

import re
from dataclasses import dataclass

from pydantic import SecretStr

from app.core.config import (
    MAX_ANALYSIS_PROVIDER_RETRIES,
    MAX_ANALYSIS_TOOL_CONCURRENCY,
    Settings,
)

APPROVED_RUFF_SELECT = "E4,E7,E9,F,B,S"
APPROVED_PROVIDER = "noop"
APPROVED_PROVIDERS = frozenset({"noop", "groq"})
DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"
# Fixed official Groq API endpoint; intentionally not configurable via settings.
GROQ_API_BASE_URL = "https://api.groq.com/openai/v1"
_GROQ_MODEL_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}")


def _require_positive_int(name: str, value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


def _require_bounded_int(name: str, value: object, maximum: int) -> int:
    checked = _require_positive_int(name, value)
    if checked > maximum:
        raise ValueError(f"{name} cannot exceed {maximum}")
    return checked


@dataclass(frozen=True)
class AnalysisLimits:
    """Hard bounds applied before tools, AI, validation, and persistence."""

    max_source_bytes: int = 1_000_000
    max_source_chars: int = 1_000_000
    max_source_lines: int = 50_000
    max_files: int = 250
    max_raw_findings: int = 1_000
    max_persisted_findings: int = 500
    max_title_chars: int = 255
    max_description_chars: int = 4_000
    max_rule_id_chars: int = 100
    max_file_path_chars: int = 2_048
    max_category_chars: int = 100
    max_severity_chars: int = 30
    max_error_message_chars: int = 2_000
    evidence_excerpt_chars: int = 2_000

    def __post_init__(self) -> None:
        for name in (
            "max_source_bytes",
            "max_source_chars",
            "max_source_lines",
            "max_files",
            "max_raw_findings",
            "max_persisted_findings",
            "max_title_chars",
            "max_description_chars",
            "max_rule_id_chars",
            "max_file_path_chars",
            "max_category_chars",
            "max_severity_chars",
            "max_error_message_chars",
            "evidence_excerpt_chars",
        ):
            _require_positive_int(name, getattr(self, name))

        if self.max_persisted_findings > self.max_raw_findings:
            raise ValueError("max_persisted_findings cannot exceed max_raw_findings")


@dataclass(frozen=True)
class StaticToolConfig:
    """Fixed, repository-independent static analyzer execution settings.

    ``total_timeout_seconds`` is a best-effort analysis budget, not a strict
    end-to-end wall-clock guarantee. Individual subprocesses remain bounded by
    ``tool_timeout_seconds`` and deterministic cleanup.
    """

    ruff_executable: str = "ruff"
    bandit_executable: str = "bandit"
    ruff_select: str = APPROVED_RUFF_SELECT
    ruff_target_version: str = "py314"
    tool_timeout_seconds: int = 30
    total_timeout_seconds: int = 300
    output_limit_bytes: int = 2_097_152
    max_concurrency: int = 2

    def __post_init__(self) -> None:
        if not self.ruff_executable or not self.bandit_executable:
            raise ValueError("tool executable paths must be non-empty")
        if self.ruff_select != APPROVED_RUFF_SELECT:
            raise ValueError("ruff_select must be E4,E7,E9,F,B,S")
        if self.ruff_target_version != "py314":
            raise ValueError("ruff_target_version must be py314")

        _require_positive_int("tool_timeout_seconds", self.tool_timeout_seconds)
        _require_positive_int("total_timeout_seconds", self.total_timeout_seconds)
        _require_positive_int("output_limit_bytes", self.output_limit_bytes)

        _require_bounded_int(
            "max_concurrency",
            self.max_concurrency,
            MAX_ANALYSIS_TOOL_CONCURRENCY,
        )

        if self.output_limit_bytes > 16 * 1024 * 1024:
            raise ValueError("output_limit_bytes cannot exceed 16 MiB")


@dataclass(frozen=True, repr=False)
class AIProviderConfig:
    """Validated provider settings for the noop default and future Groq adapter.

    The Groq endpoint is fixed (``GROQ_API_BASE_URL``); no arbitrary provider
    URL is configurable. The API key is held only as a ``SecretStr`` and is
    excluded from representations and error messages.
    """

    provider_name: str = APPROVED_PROVIDER
    timeout_seconds: int = 20
    max_retries: int = 2
    max_concurrency: int = 1
    groq_api_key: SecretStr | None = None
    groq_model: str = DEFAULT_GROQ_MODEL

    def __post_init__(self) -> None:
        if self.provider_name not in APPROVED_PROVIDERS:
            raise ValueError("provider_name must be noop or groq")

        _require_positive_int("timeout_seconds", self.timeout_seconds)

        if not isinstance(self.max_retries, int) or isinstance(self.max_retries, bool):
            raise TypeError("max_retries must be an integer")

        if self.max_retries < 0:
            raise ValueError("max_retries must not be negative")

        if self.max_retries > MAX_ANALYSIS_PROVIDER_RETRIES:
            raise ValueError(
                f"max_retries cannot exceed {MAX_ANALYSIS_PROVIDER_RETRIES}"
            )

        _require_positive_int("max_concurrency", self.max_concurrency)

        if self.groq_api_key is not None and not isinstance(
            self.groq_api_key, SecretStr
        ):
            raise TypeError("groq_api_key must be a SecretStr")

        if (
            not isinstance(self.groq_model, str)
            or _GROQ_MODEL_PATTERN.fullmatch(self.groq_model) is None
        ):
            raise ValueError("groq_model must be a valid model identifier")

        if self.provider_name == "groq" and (
            self.groq_api_key is None
            or not self.groq_api_key.get_secret_value().strip()
        ):
            raise ValueError("groq provider requires a non-empty API key")

    def __repr__(self) -> str:
        key_state = "<unset>" if self.groq_api_key is None else "<redacted>"
        return (
            f"AIProviderConfig(provider_name={self.provider_name!r}, "
            f"timeout_seconds={self.timeout_seconds!r}, "
            f"max_retries={self.max_retries!r}, "
            f"max_concurrency={self.max_concurrency!r}, "
            f"groq_api_key={key_state}, "
            f"groq_model={self.groq_model!r})"
        )


@dataclass(frozen=True)
class AnalysisConfig:
    """Complete validated configuration for one analysis engine instance."""

    limits: AnalysisLimits
    static: StaticToolConfig
    ai: AIProviderConfig

    def __post_init__(self) -> None:
        if not isinstance(self.limits, AnalysisLimits):
            raise TypeError("limits must be AnalysisLimits")

        if not isinstance(self.static, StaticToolConfig):
            raise TypeError("static must be StaticToolConfig")

        if not isinstance(self.ai, AIProviderConfig):
            raise TypeError("ai must be AIProviderConfig")


def analysis_config_from_settings(settings: Settings) -> AnalysisConfig:
    """Build validated analysis configuration from central application settings."""

    return AnalysisConfig(
        limits=AnalysisLimits(
            max_files=settings.ANALYSIS_MAX_FILES,
            max_raw_findings=settings.ANALYSIS_MAX_RAW_FINDINGS,
            max_persisted_findings=settings.ANALYSIS_MAX_PERSISTED_FINDINGS,
        ),
        static=StaticToolConfig(
            ruff_executable=settings.ANALYSIS_RUFF_EXECUTABLE,
            bandit_executable=settings.ANALYSIS_BANDIT_EXECUTABLE,
            ruff_select=settings.ANALYSIS_RUFF_SELECT,
            tool_timeout_seconds=settings.ANALYSIS_TOOL_TIMEOUT_SECONDS,
            total_timeout_seconds=settings.ANALYSIS_TOTAL_STATIC_TIMEOUT_SECONDS,
            output_limit_bytes=settings.ANALYSIS_TOOL_OUTPUT_LIMIT_BYTES,
            max_concurrency=settings.ANALYSIS_TOOL_CONCURRENCY,
        ),
        ai=AIProviderConfig(
            provider_name=settings.ANALYSIS_PROVIDER,
            timeout_seconds=settings.ANALYSIS_PROVIDER_TIMEOUT_SECONDS,
            max_retries=settings.ANALYSIS_PROVIDER_MAX_RETRIES,
            groq_api_key=(
                settings.ANALYSIS_GROQ_API_KEY
                if settings.ANALYSIS_GROQ_API_KEY.get_secret_value()
                else None
            ),
            groq_model=settings.ANALYSIS_GROQ_MODEL,
        ),
    )


__all__ = [
    "APPROVED_PROVIDER",
    "APPROVED_PROVIDERS",
    "APPROVED_RUFF_SELECT",
    "DEFAULT_GROQ_MODEL",
    "GROQ_API_BASE_URL",
    "AIProviderConfig",
    "AnalysisConfig",
    "AnalysisLimits",
    "StaticToolConfig",
    "analysis_config_from_settings",
]
