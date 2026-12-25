"""Atomic terminal persistence for Day 7 analysis results.

This service never creates a running row. A successful run and all of its
findings are inserted in one transaction; a failed run is inserted alone in one
transaction. No database write is retried here.

When a ``job_id`` is supplied, ``AnalysisRun.job_id`` uniqueness provides
job-level idempotency. On a uniqueness conflict, a fresh session read-verifies
``job_id``, ``repository_id``, ``commit_sha``, and terminal status before
treating the conflict as a successful replay; any missing or mismatched identity
or status is a safe failure.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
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
_JOB_ID_CONSTRAINT = "uq_analysis_runs_job_id"
_SQLITE_JOB_ID_UNIQUE_MESSAGE = "UNIQUE constraint failed: analysis_runs.job_id"
_MYSQL_DUP_ENTRY_ERRNO = 1062
_MYSQL_JOB_ID_KEY_PATTERN = re.compile(
    rf"\bfor key\s+['\"]?(?:analysis_runs\.)?{_JOB_ID_CONSTRAINT}['\"]?(?=$|[\s,;])"
)


class AnalysisPersistenceError(AppException):
    """Safe exception for a failed terminal persistence transaction."""

    status_code = 503
    code = "analysis_persistence_failed"
    message = "Analysis results could not be persisted."


class _AnalysisJobConflict(Exception):
    """Internal signal for the exact ``uq_analysis_runs_job_id`` conflict."""


@dataclass(frozen=True, slots=True)
class PersistedAnalysisRun:
    """Immutable identity of a newly persisted or replayed analysis run."""

    id: str
    job_id: str | None
    repository_id: str
    commit_sha: str
    status: str


def _naive_utc() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _safe_error_message(message: str | None) -> str:
    value = (message or "analysis_failed").strip() or "analysis_failed"
    return value[:2000]


def _is_job_id_unique_conflict(exc: IntegrityError, db: Session) -> bool:
    """Identify only the exact ``uq_analysis_runs_job_id`` uniqueness violation.

    MySQL/PyMySQL reports structured ``ER_DUP_ENTRY`` (1062) together with the
    violated key name. SQLite reports the table/column form
    ``UNIQUE constraint failed: analysis_runs.job_id`` rather than the declared
    constraint name. Any other integrity error (or unknown dialect/driver) is
    treated as an ordinary persistence failure, never as a job replay.
    """

    try:
        dialect = db.get_bind().dialect.name
    except Exception:  # noqa: BLE001 - unknown dialect means unknown constraint
        return False
    original = exc.orig
    args = getattr(original, "args", ())
    if dialect in {"mysql", "mariadb"}:
        return (
            len(args) >= 2
            and args[0] == _MYSQL_DUP_ENTRY_ERRNO
            and isinstance(args[1], str)
            and _MYSQL_JOB_ID_KEY_PATTERN.search(args[1]) is not None
        )
    if dialect == "sqlite":
        return (
            isinstance(original, sqlite3.IntegrityError)
            and len(args) == 1
            and args[0] == _SQLITE_JOB_ID_UNIQUE_MESSAGE
        )
    return False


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

    def __init__(
        self,
        db: Session,
        session_factory: Callable[[], Session] | None = None,
    ) -> None:
        self.db = db
        self.session_factory = session_factory

    def persist_completed_result(
        self,
        result: RepositoryAnalysisResult,
        trigger_type: str = TRIGGER_TYPE_MANUAL,
        started_at: datetime | None = None,
        *,
        job_id: str | None = None,
    ) -> int:
        """Insert one succeeded run and its findings atomically."""

        try:
            _, findings = self._write_terminal(
                result,
                job_id=job_id,
                trigger_type=trigger_type,
                started_at=started_at,
                status=ANALYSIS_STATUS_SUCCEEDED,
                with_findings=True,
                error_message=None,
            )
        except AnalysisPersistenceError:
            raise
        except Exception:  # noqa: BLE001 - map any unexpected failure to a safe generic error
            raise AnalysisPersistenceError() from None

        count = len(findings or [])
        result.summary.persisted_finding_count = count
        return count

    def persist_failed_result(
        self,
        result: RepositoryAnalysisResult,
        trigger_type: str = TRIGGER_TYPE_MANUAL,
        started_at: datetime | None = None,
        *,
        job_id: str | None = None,
    ) -> None:
        """Insert one failed run with a safe generic error and no findings."""

        try:
            self._write_terminal(
                result,
                job_id=job_id,
                trigger_type=trigger_type,
                started_at=started_at,
                status=ANALYSIS_STATUS_FAILED,
                with_findings=False,
                error_message=_safe_error_message(result.error_message),
            )
        except AnalysisPersistenceError:
            raise
        except Exception:  # noqa: BLE001 - map any unexpected failure to a safe generic error
            raise AnalysisPersistenceError() from None

    def persist_terminal_result(
        self,
        result: RepositoryAnalysisResult,
        *,
        job_id: str | None = None,
        trigger_type: str = TRIGGER_TYPE_MANUAL,
        started_at: datetime | None = None,
    ) -> PersistedAnalysisRun:
        """Persist one terminal result atomically or replay a matching same-job run.

        Uses ``persist_completed_result`` semantics for ``complete`` and
        ``partial_static`` and ``persist_failed_result`` semantics for ``failed``.
        On a ``job_id`` uniqueness conflict, a fresh session from
        ``session_factory`` verifies all three identities and the expected
        terminal status before returning the existing run identity; no duplicate
        run or findings are inserted.
        """

        if job_id is not None and self.session_factory is None:
            raise AnalysisPersistenceError() from None

        if result.outcome == "failed":
            status = ANALYSIS_STATUS_FAILED
            with_findings = False
            error_message = _safe_error_message(result.error_message)
        elif result.outcome in ("complete", "partial_static"):
            status = ANALYSIS_STATUS_SUCCEEDED
            with_findings = True
            error_message = None
        else:
            raise AnalysisPersistenceError() from None

        try:
            identity, findings = self._write_terminal(
                result,
                job_id=job_id,
                trigger_type=trigger_type,
                started_at=started_at,
                status=status,
                with_findings=with_findings,
                error_message=error_message,
            )
        except _AnalysisJobConflict:
            assert job_id is not None
            self._close_failed_session()
            return self._replay_existing_run(job_id, result, expected_status=status)
        except AnalysisPersistenceError:
            raise
        except Exception:  # noqa: BLE001 - map any unexpected failure to a safe generic error
            raise AnalysisPersistenceError() from None

        if findings is not None:
            result.summary.persisted_finding_count = len(findings)
        return identity

    def _close_failed_session(self) -> None:
        """End any failed transaction and close the original session safely."""

        failed = False
        try:
            self.db.rollback()
        except Exception:  # noqa: BLE001 - never leak rollback internals
            failed = True
        try:
            self.db.close()
        except Exception:  # noqa: BLE001 - never leak close internals
            failed = True
        if failed:
            raise AnalysisPersistenceError() from None

    def _write_terminal(
        self,
        result: RepositoryAnalysisResult,
        *,
        job_id: str | None,
        trigger_type: str,
        started_at: datetime | None,
        status: str,
        with_findings: bool,
        error_message: str | None,
    ) -> tuple[PersistedAnalysisRun, list[ValidatedFinding] | None]:
        findings: list[ValidatedFinding] | None = None
        if with_findings:
            try:
                findings = self._prepared_findings(result)
            except Exception:  # noqa: BLE001 - finding validation details must never leak
                raise AnalysisPersistenceError(
                    message="Finding data failed validation."
                ) from None
        try:
            run_id = str(uuid4())
        except Exception:  # noqa: BLE001 - map any unexpected failure to a safe generic error
            raise AnalysisPersistenceError() from None
        started = started_at or result.started_at
        completed = result.completed_at or _naive_utc()
        try:
            with self.db.begin():
                self.db.add(
                    AnalysisRun(
                        id=run_id,
                        job_id=job_id,
                        repository_id=result.repository_id,
                        commit_sha=result.commit_sha,
                        status=status,
                        trigger_type=trigger_type[:30],
                        started_at=started,
                        completed_at=completed,
                        error_message=error_message,
                    )
                )
                self.db.flush()
                if findings is not None:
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
        except IntegrityError as exc:
            if job_id is not None and _is_job_id_unique_conflict(exc, self.db):
                raise _AnalysisJobConflict() from None
            raise AnalysisPersistenceError() from None
        except Exception:  # noqa: BLE001 - map any unexpected failure to a safe generic error
            raise AnalysisPersistenceError() from None

        return (
            PersistedAnalysisRun(
                id=run_id,
                job_id=job_id,
                repository_id=result.repository_id,
                commit_sha=result.commit_sha,
                status=status,
            ),
            findings,
        )

    def _replay_existing_run(
        self,
        job_id: str,
        result: RepositoryAnalysisResult,
        *,
        expected_status: str,
    ) -> PersistedAnalysisRun:
        """Verify all identities and terminal status before returning a replay."""

        if self.session_factory is None:
            raise AnalysisPersistenceError() from None
        try:
            with self.session_factory() as fresh:
                with fresh.begin():
                    existing = fresh.scalars(
                        select(AnalysisRun).where(AnalysisRun.job_id == job_id)
                    ).one_or_none()
                if existing is None:
                    raise AnalysisPersistenceError() from None
                identity = PersistedAnalysisRun(
                    id=existing.id,
                    job_id=existing.job_id,
                    repository_id=existing.repository_id,
                    commit_sha=existing.commit_sha,
                    status=existing.status,
                )
        except AnalysisPersistenceError:
            raise
        except Exception:  # noqa: BLE001 - map any unexpected failure to a safe generic error
            raise AnalysisPersistenceError() from None
        if (
            identity.job_id != job_id
            or identity.repository_id != result.repository_id
            or identity.commit_sha != result.commit_sha
            or identity.status != expected_status
        ):
            raise AnalysisPersistenceError() from None
        return identity

    @staticmethod
    def _prepared_findings(result: RepositoryAnalysisResult) -> list[ValidatedFinding]:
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
    "PersistedAnalysisRun",
]
