"""Atomic terminal persistence for Day 7 analysis results.

This service never creates a running row. A successful run and all of its
findings are inserted in one transaction; a failed run is inserted alone in one
transaction. No database write is retried here.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy.orm import Session

from app.core.exceptions import AppException
from app.models.analysis_run import AnalysisRun
from app.models.finding import Finding
from app.schemas.analysis import RepositoryAnalysisResult, ValidatedFinding
from app.schemas.repository_code import validate_repository_id
from app.services.finding_pipeline import redact_text

FINDING_STATUS_OPEN = "open"
ANALYSIS_STATUS_SUCCEEDED = "succeeded"
ANALYSIS_STATUS_FAILED = "failed"
TRIGGER_TYPE_MANUAL = "manual"
_MAX_DESCRIPTION_CHARS = 4000


class AnalysisPersistenceError(AppException):
    """Safe exception for a failed terminal persistence transaction."""

    status_code = 503
    code = "analysis_persistence_failed"
    message = "Analysis results could not be persisted."


def _naive_utc() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _safe_error_message(message: str | None) -> str:
    value = (message or "analysis_failed").strip() or "analysis_failed"
    return value[:2000]


def _validate_finding(finding: ValidatedFinding) -> None:
    if len(finding.rule_id) > 100:
        raise ValueError("rule_id exceeds database length")
    if len(finding.fingerprint) > 255:
        raise ValueError("fingerprint exceeds database length")
    if len(finding.title) > 255:
        raise ValueError("title exceeds database length")
    if len(finding.description) > _MAX_DESCRIPTION_CHARS:
        raise ValueError("description exceeds policy length")
    if len(finding.severity) > 30:
        raise ValueError("severity exceeds database length")
    if len(finding.category) > 100:
        raise ValueError("category exceeds database length")
    if len(finding.file_path) > 2048:
        raise ValueError("file_path exceeds database length")
    if finding.line_number is not None and finding.line_number > 2_147_483_647:
        raise ValueError("line_number exceeds database range")
    validate_repository_id(finding.repository_id)


class AnalysisPersistenceService:
    """Persist terminal analysis outcomes with strict field bounds."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def persist_completed_result(
        self,
        result: RepositoryAnalysisResult,
        trigger_type: str = TRIGGER_TYPE_MANUAL,
        started_at: datetime | None = None,
    ) -> int:
        """Insert one succeeded run and its findings atomically."""

        try:
            findings = self._prepared_findings(result)
        except Exception:  # noqa: BLE001
            # Keep unexpected finding-validation failures behind a safe API error.
            raise AnalysisPersistenceError(
                message="Finding data failed validation."
            ) from None

        try:
            run_id = str(uuid4())
        except Exception:  # noqa: BLE001
            # Keep unexpected identifier-generation failures behind a safe API error.
            raise AnalysisPersistenceError() from None

        started = started_at or result.started_at
        completed = result.completed_at or _naive_utc()

        try:
            with self.db.begin():
                self.db.add(
                    AnalysisRun(
                        id=run_id,
                        repository_id=result.repository_id,
                        commit_sha=result.commit_sha,
                        status=ANALYSIS_STATUS_SUCCEEDED,
                        trigger_type=trigger_type[:30],
                        started_at=started,
                        completed_at=completed,
                        error_message=None,
                    )
                )
                self.db.flush()

                for finding in findings:
                    self.db.add(
                        Finding(
                            id=str(uuid4()),
                            analysis_id=run_id,
                            repository_id=result.repository_id,
                            rule_id=finding.rule_id,
                            fingerprint=finding.fingerprint,
                            title=finding.title,
                            description=redact_text(
                                finding.description, _MAX_DESCRIPTION_CHARS
                            ),
                            severity=finding.final_severity,
                            category=finding.final_category,
                            file_path=finding.file_path,
                            line_number=finding.line_number,
                            status=FINDING_STATUS_OPEN,
                        )
                    )
        except Exception:  # noqa: BLE001
            # Preserve atomic rollback and prevent database internals from escaping.
            raise AnalysisPersistenceError() from None

        result.summary.persisted_finding_count = len(findings)
        return len(findings)

    def persist_failed_result(
        self,
        result: RepositoryAnalysisResult,
        trigger_type: str = TRIGGER_TYPE_MANUAL,
        started_at: datetime | None = None,
    ) -> None:
        """Insert one failed run with a safe generic error and no findings."""

        started = started_at or result.started_at
        completed = result.completed_at or _naive_utc()

        try:
            run_id = str(uuid4())
        except Exception:  # noqa: BLE001
            # Keep unexpected identifier-generation failures behind a safe API error.
            raise AnalysisPersistenceError() from None

        try:
            with self.db.begin():
                self.db.add(
                    AnalysisRun(
                        id=run_id,
                        repository_id=result.repository_id,
                        commit_sha=result.commit_sha,
                        status=ANALYSIS_STATUS_FAILED,
                        trigger_type=trigger_type[:30],
                        started_at=started,
                        completed_at=completed,
                        error_message=_safe_error_message(result.error_message),
                    )
                )
        except Exception:  # noqa: BLE001
            # Preserve atomic rollback and prevent database internals from escaping.
            raise AnalysisPersistenceError() from None

    @staticmethod
    def _prepared_findings(
        result: RepositoryAnalysisResult,
    ) -> list[ValidatedFinding]:
        findings: list[ValidatedFinding] = []
        seen: set[str] = set()

        for finding in result.findings:
            _validate_finding(finding)

            if finding.fingerprint in seen:
                continue

            seen.add(finding.fingerprint)
            findings.append(finding)

        return findings


__all__ = [
    "ANALYSIS_STATUS_FAILED",
    "ANALYSIS_STATUS_SUCCEEDED",
    "FINDING_STATUS_OPEN",
    "TRIGGER_TYPE_MANUAL",
    "AnalysisPersistenceError",
    "AnalysisPersistenceService",
]
