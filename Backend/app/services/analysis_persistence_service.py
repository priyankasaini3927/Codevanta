"""Atomic terminal persistence for Day 7 analysis results.

This service never creates a running row. A successful run and all of its
findings are inserted in one transaction; a failed run is inserted alone in one
transaction. No database write is retried here.

Transaction ownership belongs to the caller. This service never begins, commits,
rolls back, or closes the caller-owned Session. The caller must provide an
active transaction before invoking persistence.

When a ``job_id`` is supplied, ``AnalysisRun.job_id`` uniqueness provides
job-level idempotency. On a uniqueness conflict, a SAVEPOINT isolates the
conflicting insert, then a fresh-session read-only check verifies ``job_id``,
``repository_id``, ``commit_sha``, and terminal status before treating the
conflict as a successful replay; any missing, mismatched, or queued winner is a
safe failure.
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
        The caller owns the transaction and session lifecycle; this method never
        begins, commits, rolls back, or closes ``self.db``.

        For a job with an existing AnalysisRun, terminal persistence locks the row
        (``FOR UPDATE`` where supported), validates identity, updates a queued row
        in place, and replays only an already-matching terminal row. When no
        AnalysisRun exists for ``job_id``, the legacy terminal insert path is
        preserved. Exact ``uq_analysis_runs_job_id`` conflicts are isolated with a
        SAVEPOINT and then resolved by a read-only fresh-session replay check.
        """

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

        if not self.db.in_transaction():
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
            # The conflicting insert was isolated by SAVEPOINT; the caller-owned
            # outer transaction remains active. Replay is read-only.
            return self._replay_existing_run(job_id, result, expected_status=status)
        except AnalysisPersistenceError:
            raise
        except Exception:  # noqa: BLE001 - map any unexpected failure to a safe generic error
            raise AnalysisPersistenceError() from None

        if findings is not None:
            result.summary.persisted_finding_count = len(findings)
        return identity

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
        started = started_at or result.started_at
        completed = result.completed_at or _naive_utc()
        if not self.db.in_transaction():
            raise AnalysisPersistenceError() from None
        try:
            if job_id is not None:
                existing = self._load_existing_run_for_job(job_id, for_update=True)
                if existing is not None and existing.status == "queued":
                    identity = self._persist_existing_run(
                        existing,
                        result=result,
                        job_id=job_id,
                        status=status,
                        started_at=started,
                        completed_at=completed,
                        findings=findings,
                        error_message=error_message,
                    )
                    return identity, findings
                # Existing terminal row: preserve legacy insert->conflict->replay
                # path so existing replay/session semantics remain unchanged.

            run_id = str(uuid4())
            run = AnalysisRun(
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
            try:
                with self.db.begin_nested():
                    self.db.add(run)
                    self.db.flush()
                    self._add_findings(run_id, result, findings)
                    if findings is not None:
                        self.db.flush()
            except IntegrityError as exc:
                if job_id is not None and _is_job_id_unique_conflict(exc, self.db):
                    # Savepoint rolled back the conflicting insert/findings; the
                    # caller-owned outer transaction remains usable for replay.
                    raise _AnalysisJobConflict() from None
                raise AnalysisPersistenceError() from None
        except _AnalysisJobConflict:
            raise
        except AnalysisPersistenceError:
            raise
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

    def _load_existing_run_for_job(
        self,
        job_id: str,
        *,
        for_update: bool,
    ) -> AnalysisRun | None:
        statement = (
            select(AnalysisRun)
            .where(AnalysisRun.job_id == job_id)
            .execution_options(populate_existing=True)
        )
        if for_update and self._supports_for_update(self.db):
            statement = statement.with_for_update()
        return self.db.scalar(statement)

    def _persist_existing_run(
        self,
        existing: AnalysisRun,
        *,
        result: RepositoryAnalysisResult,
        job_id: str,
        status: str,
        started_at: datetime,
        completed_at: datetime,
        findings: list[ValidatedFinding] | None,
        error_message: str | None,
    ) -> PersistedAnalysisRun:
        self._validate_existing_run_identity(
            existing, job_id=job_id, result=result
        )
        if existing.status == status:
            # Matching terminal replay: preserve row and never duplicate findings.
            return self._identity(existing)

        if existing.status != "queued":
            # Terminal identity/status mismatch or unknown status: fail safely.
            raise AnalysisPersistenceError() from None

        try:
            existing.status = status
            existing.started_at = started_at
            existing.completed_at = completed_at
            existing.error_message = error_message
            self.db.flush()
            self._add_findings(existing.id, result, findings)
            self.db.flush()
        except IntegrityError:
            # Caller owns rollback of the failed transaction.
            raise AnalysisPersistenceError() from None
        return self._identity(existing)

    def _add_findings(
        self,
        run_id: str,
        result: RepositoryAnalysisResult,
        findings: list[ValidatedFinding] | None,
    ) -> None:
        if findings is None:
            return
        for finding in findings:
            self.db.add(
                Finding(
                    id=str(uuid4()),
                    analysis_id=run_id,
                    repository_id=result.repository_id,
                    rule_id=finding.rule_id,
                    fingerprint=finding.fingerprint,
                    title=finding.title,
                    description=redact_text(finding.description, _MAX_DESCRIPTION_CHARS),
                    severity=finding.final_severity,
                    category=finding.final_category,
                    file_path=finding.file_path,
                    line_number=finding.line_number,
                    status=FINDING_STATUS_OPEN,
                )
            )

    @staticmethod
    def _validate_existing_run_identity(
        existing: AnalysisRun,
        *,
        job_id: str,
        result: RepositoryAnalysisResult,
    ) -> None:
        if (
            existing.job_id != job_id
            or existing.repository_id != result.repository_id
            or existing.commit_sha != result.commit_sha
        ):
            raise AnalysisPersistenceError() from None

    @staticmethod
    def _identity(existing: AnalysisRun) -> PersistedAnalysisRun:
        return PersistedAnalysisRun(
            id=existing.id,
            job_id=existing.job_id,
            repository_id=existing.repository_id,
            commit_sha=existing.commit_sha,
            status=existing.status,
        )

    @staticmethod
    def _supports_for_update(session: Session) -> bool:
        try:
            return session.get_bind().dialect.name not in {"sqlite"}
        except Exception:  # noqa: BLE001 - fail closed to plain select
            return False

    def _replay_existing_run(
        self,
        job_id: str,
        result: RepositoryAnalysisResult,
        *,
        expected_status: str,
    ) -> PersistedAnalysisRun:
        """Read-only replay check after an exact job_id uniqueness conflict.

        The winner row is read in a fresh session with ``FOR UPDATE`` where
        supported so MySQL REPEATABLE READ cannot return a stale snapshot.
        This method never mutates AnalysisRun rows, never inserts findings, and
        never transitions queued rows. A queued winner or mismatch is a safe error.
        """

        if self.session_factory is None:
            raise AnalysisPersistenceError() from None
        try:
            with self.session_factory() as fresh, fresh.begin():
                statement = (
                    select(AnalysisRun)
                    .where(AnalysisRun.job_id == job_id)
                    .execution_options(populate_existing=True)
                )
                if self._supports_for_update(fresh):
                    statement = statement.with_for_update()
                existing = fresh.scalar(statement)
                if existing is None:
                    raise AnalysisPersistenceError() from None
                if (
                    existing.job_id != job_id
                    or existing.repository_id != result.repository_id
                    or existing.commit_sha != result.commit_sha
                ):
                    raise AnalysisPersistenceError() from None
                if existing.status == expected_status:
                    return self._identity(existing)
                # Queued winner or terminal-status mismatch: fail safely.
                # No transition/findings are written in this fresh session.
                raise AnalysisPersistenceError() from None
        except AnalysisPersistenceError:
            raise
        except Exception:  # noqa: BLE001 - map any unexpected failure to a safe generic error
            raise AnalysisPersistenceError() from None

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
