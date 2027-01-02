"""In-process orchestration for the Day 7 analysis engine.

The service never enqueues jobs, exposes HTTP routes, or holds a database
session open while tools or providers execute. Persistence happens once, at a
terminal outcome.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import UTC, datetime

from app.core.analysis_config import (
    AIProviderConfig,
    AnalysisConfig,
    analysis_config_from_settings,
)
from app.core.config import settings
from app.core.exceptions import AppException
from app.schemas.analysis import (
    AnalysisIssue,
    AnalysisOutcome,
    AnalysisRequest,
    ProviderFindingsEnvelope,
    RawFinding,
    RepositoryAnalysisResult,
    ToolStatus,
    canonical_json,
)
from app.schemas.repository_code import RepositoryCodeSnapshot
from app.services.ai_provider import (
    AIProvider,
    AIProviderError,
    build_minimal_context,
)
from app.services.ai_provider_factory import build_ai_provider
from app.services.analysis_input_service import (
    AnalysisInputError,
    bind_analysis_input,
)
from app.services.analysis_persistence_service import AnalysisPersistenceService
from app.services.code_understanding_service import (
    CodeUnderstandingConfig,
    CodeUnderstandingService,
)
from app.services.finding_pipeline import build_result, issue, process_findings
from app.services.static_analysis_service import StaticAnalysisService


class AnalysisExecutionError(AppException):
    """Safe error preserving analysis and persistence failure codes."""

    status_code = 500

    def __init__(
        self,
        analysis_code: str,
        persistence_code: str | None = None,
    ) -> None:
        self.analysis_code = analysis_code
        self.persistence_code = persistence_code

        if persistence_code and analysis_code != "analysis_succeeded":
            message = (
                f"Analysis failed ({analysis_code}); "
                f"terminal persistence failed ({persistence_code})."
            )
            code = "analysis_and_persistence_failed"
        elif persistence_code:
            message = f"Terminal persistence failed ({persistence_code})."
            code = "analysis_persistence_failed"
        else:
            message = f"Analysis failed ({analysis_code})."
            code = "analysis_failed"

        super().__init__(message=message, code=code)


def _utc_now_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class CodeAnalysisService:
    """Analyze one commit-pinned Day 5 snapshot in-process."""

    def __init__(
        self,
        config: AnalysisConfig | None = None,
        persistence: AnalysisPersistenceService | None = None,
        understanding_service: CodeUnderstandingService | None = None,
        static_service: StaticAnalysisService | None = None,
        provider: AIProvider | None = None,
        provider_factory: Callable[[AIProviderConfig], AIProvider] | None = None,
    ) -> None:
        self.config = config or analysis_config_from_settings(settings)
        self.persistence = persistence
        selected_factory = (
            provider_factory if provider_factory is not None else build_ai_provider
        )
        self.provider = (
            provider if provider is not None else selected_factory(self.config.ai)
        )

        understanding_config = CodeUnderstandingConfig(
            max_source_chars=self.config.limits.max_source_chars,
            max_source_lines=self.config.limits.max_source_lines,
        )

        self.understanding_service = understanding_service or CodeUnderstandingService(
            understanding_config
        )
        self.static_service = static_service or StaticAnalysisService(self.config)

    def analyze(
        self,
        snapshot: RepositoryCodeSnapshot,
        request: AnalysisRequest | None = None,
    ) -> RepositoryAnalysisResult:
        """Bind input, analyze, and persist exactly one terminal result."""

        request = request or AnalysisRequest()
        started_at = _utc_now_naive()

        try:
            understanding = self.understanding_service.understand_repository_code(
                snapshot
            )
            input_data = bind_analysis_input(
                snapshot, understanding, self.config.limits
            )
        except (AnalysisInputError, ValueError, TypeError) as exc:
            code = (
                exc.code if isinstance(exc, AppException) else "analysis_input_invalid"
            )
            result = self._input_failure_result(snapshot, code, started_at)
            self._persist_terminal(result, request.trigger_type, started_at, code)
            return result

        issues: list[AnalysisIssue] = []
        static_result = self.static_service.run(input_data)
        issues.extend(static_result.issues)

        if not static_result.ruff_ok:
            self._add_issue_once(
                issues,
                issue(
                    "ruff_unavailable", "Ruff did not complete successfully.", "ruff"
                ),
            )

        if not static_result.bandit_ok:
            self._add_issue_once(
                issues,
                issue(
                    "bandit_unavailable",
                    "Bandit did not complete successfully.",
                    "bandit",
                ),
            )

        if not static_result.ruff_ok and not static_result.bandit_ok:
            self._add_issue_once(
                issues,
                issue(
                    "static_analysis_unavailable",
                    "No static analyzer produced usable output.",
                ),
            )

            result = build_result(
                input_data,
                [],
                "failed",
                issues,
                [
                    ToolStatus(name="ruff", status="failed", finding_count=0),
                    ToolStatus(name="bandit", status="failed", finding_count=0),
                ],
                0,
                self.provider.name,
                started_at,
                _utc_now_naive(),
                error_message="static_analysis_unavailable",
            )

            self._persist_terminal(
                result,
                request.trigger_type,
                started_at,
                "static_analysis_unavailable",
            )
            return result

        ai_candidates: list[RawFinding] = []
        ai_ok = True

        if self.provider.requires_context:
            context = build_minimal_context(
                input_data, static_result.findings, self.config.limits
            )
        else:
            context = None

        try:
            provider_result = self.provider.complete_json(
                context,
                ProviderFindingsEnvelope,
                self.config.ai,
            )

            if provider_result.unavailable:
                ai_ok = False
                self._add_issue_once(
                    issues,
                    issue(
                        "provider_unavailable", "The AI provider is unavailable.", "ai"
                    ),
                )
            else:
                ai_candidates = [
                    candidate
                    for candidate in provider_result.candidates
                    if candidate.source == "ai"
                ]

        except AIProviderError:
            ai_ok = False
            self._add_issue_once(
                issues,
                issue("provider_unavailable", "The AI provider is unavailable.", "ai"),
            )

        except Exception:  # noqa: BLE001
            # Provider implementations are an external boundary; fail safely
            # without exposing unexpected provider exceptions.
            ai_ok = False
            self._add_issue_once(
                issues,
                issue(
                    "invalid_provider_output",
                    "The AI provider returned invalid output.",
                    "ai",
                ),
            )

        raw_findings = list(static_result.findings) + ai_candidates
        raw_findings.sort(
            key=lambda item: (
                item.file_path,
                item.line_number or 0,
                item.rule_id,
                item.source,
            )
        )

        if len(raw_findings) > self.config.limits.max_raw_findings:
            raw_findings = raw_findings[: self.config.limits.max_raw_findings]
            self._add_issue_once(
                issues,
                issue("finding_limit_exceeded", "Raw findings were limited by policy."),
            )

        findings = process_findings(
            input_data, raw_findings, self.config.limits, issues
        )

        analyzers = [
            ToolStatus(
                name="ruff",
                status="ok" if static_result.ruff_ok else "failed",
                finding_count=sum(
                    1 for item in static_result.findings if item.source == "ruff"
                ),
            ),
            ToolStatus(
                name="bandit",
                status="ok" if static_result.bandit_ok else "failed",
                finding_count=sum(
                    1 for item in static_result.findings if item.source == "bandit"
                ),
            ),
        ]

        outcome: AnalysisOutcome = (
            "complete"
            if static_result.ruff_ok and static_result.bandit_ok and ai_ok
            else "partial_static"
        )

        result = build_result(
            input_data,
            findings,
            outcome,
            issues,
            analyzers,
            len(raw_findings),
            self.provider.name,
            started_at,
            _utc_now_naive(),
        )

        self._persist_terminal(
            result,
            request.trigger_type,
            started_at,
            "analysis_succeeded",
        )

        return result

    def _persist_terminal(
        self,
        result: RepositoryAnalysisResult,
        trigger_type: str,
        started_at: datetime,
        analysis_code: str,
    ) -> None:
        if self.persistence is None:
            return

        try:
            if result.outcome == "failed":
                self.persistence.persist_failed_result(result, trigger_type, started_at)
            else:
                self.persistence.persist_completed_result(
                    result, trigger_type, started_at
                )

        except AppException as exc:
            persistence_code = (
                exc.code if isinstance(exc, AppException) else "persistence_failed"
            )
            raise AnalysisExecutionError(analysis_code, persistence_code) from exc

        except Exception:  # noqa: BLE001
            # Persistence is a service boundary; expose only the safe failure code.
            raise AnalysisExecutionError(
                analysis_code, "analysis_persistence_failed"
            ) from None

    @staticmethod
    def _add_issue_once(issues: list[AnalysisIssue], candidate: AnalysisIssue) -> None:
        if all(existing.code != candidate.code for existing in issues):
            issues.append(candidate)

    def _input_failure_result(
        self,
        snapshot: RepositoryCodeSnapshot,
        code: str,
        started_at: datetime,
    ) -> RepositoryAnalysisResult:
        from app.schemas.analysis import AnalysisSummary

        digest = _digest(
            canonical_json(
                [
                    "codevanta.analysis.input.failure.v1",
                    snapshot.repository_id,
                    snapshot.commit_sha,
                    sorted(file.file_path for file in snapshot.files),
                    sorted(item.file_path for item in snapshot.skipped_files),
                ]
            )
        )

        return RepositoryAnalysisResult(
            repository_id=snapshot.repository_id,
            github_repo_id=snapshot.github_repo_id,
            commit_sha=snapshot.commit_sha,
            input_digest=digest,
            understanding_digest=digest,
            outcome="failed",
            findings=[],
            summary=AnalysisSummary(
                files_analyzed=0,
                files_skipped=len(snapshot.skipped_files),
                files_errored=0,
                raw_finding_count=0,
                validated_finding_count=0,
                analyzers=[],
                provider_name=self.provider.name,
                partial=False,
            ),
            issues=[
                issue("analysis_input_invalid", "Analysis input failed validation.")
            ],
            error_message=code,
            started_at=started_at,
            completed_at=_utc_now_naive(),
        )


__all__ = ["AnalysisExecutionError", "CodeAnalysisService"]
