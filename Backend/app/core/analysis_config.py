"""Validated configuration for the Day 7 analysis engine."""

from __future__ import annotations

from dataclasses import dataclass

from app.core.config import MAX_ANALYSIS_TOOL_CONCURRENCY, Settings

APPROVED_RUFF_SELECT = "E4,E7,E9,F,B,S"
APPROVED_PROVIDER = "noop"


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


@dataclass(frozen=True)
class AIProviderConfig:
    """Minimal provider settings for the noop-only MVP."""

    provider_name: str = APPROVED_PROVIDER
    timeout_seconds: int = 20
    max_retries: int = 2
    max_concurrency: int = 1

    def __post_init__(self) -> None:
        if self.provider_name != APPROVED_PROVIDER:
            raise ValueError("only the noop provider is enabled in the MVP")

        _require_positive_int("timeout_seconds", self.timeout_seconds)

        if not isinstance(self.max_retries, int) or isinstance(self.max_retries, bool):
            raise TypeError("max_retries must be an integer")

        if self.max_retries < 0:
            raise ValueError("max_retries must not be negative")

        _require_positive_int("max_concurrency", self.max_concurrency)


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
        ai=AIProviderConfig(provider_name=settings.ANALYSIS_PROVIDER),
    )


__all__ = [
    "APPROVED_PROVIDER",
    "APPROVED_RUFF_SELECT",
    "AIProviderConfig",
    "AnalysisConfig",
    "AnalysisLimits",
    "StaticToolConfig",
    "analysis_config_from_settings",
]
