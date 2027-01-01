"""Boundaries and production ``AnalysisRunHandler`` orchestration for ``analysis_run``.

This module reuses the existing ``app.schemas.job.AnalysisRunPayload`` model as
the single payload contract and converts invalid inputs into the documented safe
terminal ``analysis_invalid_payload`` failure. Ownership authorization delegates
to the existing M3 predicate without duplicating its checks, and snapshot
retrieval delegates to ``app.services.repository_snapshot_store.get``.

The production ``AnalysisRunHandler`` composes the verified M1-M10 functions in
contract order. It does not perform GitHub/ref resolution, duplicate validation,
persistence, or failure mapping, and it never mutates worker ``jobs`` rows:
lifecycle, lease ownership, retry policy, and fencing belong to the worker
runtime.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import get_args

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.core.analysis_config import AnalysisConfig, analysis_config_from_settings
from app.schemas.analysis import (
    AnalysisIssue,
    AnalysisIssueCode,
    AnalysisRequest,
    AnalysisSummary,
    RepositoryAnalysisResult,
    canonical_json,
)
from app.schemas.job import AnalysisRunPayload
from app.schemas.repository_code import RepositoryCodeSnapshot
from app.services import repository_snapshot_store
from app.services.analysis_persistence_service import (
    AnalysisPersistenceError,
    AnalysisPersistenceService,
    PersistedAnalysisRun,
)
from app.services.code_analysis_service import (
    AnalysisExecutionError,
    CodeAnalysisService,
)
from app.services.code_understanding_service import CodeUnderstandingService
from app.worker.contracts import (
    JobExecutionContext,
    JobExecutionResult,
    JobFailureClass,
    JobOutcome,
)
from app.worker.errors import LeaseLostError, RetryableJobError, TerminalJobError
from app.worker.repo_snapshot_ownership import (
    validate_repo_snapshot_ownership_in_session,
)

ANALYSIS_INVALID_PAYLOAD_CODE = "analysis_invalid_payload"
ANALYSIS_INVALID_PAYLOAD_MESSAGE = "Analysis run failed."
ANALYSIS_SNAPSHOT_MISSING_CODE = "analysis_snapshot_missing"
ANALYSIS_SNAPSHOT_INVALID_CODE = "analysis_snapshot_invalid"
ANALYSIS_SNAPSHOT_MESSAGE = "Analysis run failed."
ANALYSIS_INPUT_INVALID_CODE = "analysis_input_invalid"
ANALYSIS_INPUT_INVALID_MESSAGE = "Analysis run failed."
ANALYSIS_PERSISTENCE_FAILED_CODE = "analysis_persistence_failed"
ANALYSIS_PERSISTENCE_MESSAGE = "Analysis results could not be persisted."
ANALYSIS_FAILED_CODE = "analysis_failed"
ANALYSIS_FAILED_MESSAGE = "Analysis run failed."

# Only genuine analysis-engine issue codes can ever be written into a failed
# ``analysis_runs.error_message``. Worker/prerequisite/runtime codes and
# exception strings are never copied. ``analysis_persistence_failed`` is
# excluded so a persistence error can never be recorded as an engine outcome.
_SAFE_FAILED_ERROR_CODES = frozenset(get_args(AnalysisIssueCode)) - {
    ANALYSIS_PERSISTENCE_FAILED_CODE,
}


def analysis_snapshot_error(code: str) -> TerminalJobError:
    """Return the safe terminal error for a missing or invalid analysis snapshot."""

    return TerminalJobError(ANALYSIS_SNAPSHOT_MESSAGE, code=code)


def analysis_input_invalid_error() -> TerminalJobError:
    """Return the safe terminal error for invalid analysis input consistency."""

    return TerminalJobError(
        ANALYSIS_INPUT_INVALID_MESSAGE,
        code=ANALYSIS_INPUT_INVALID_CODE,
    )


def analysis_persistence_error() -> TerminalJobError:
    """Return the safe terminal error for a failed or inconsistent persistence."""

    return TerminalJobError(
        ANALYSIS_PERSISTENCE_MESSAGE,
        code=ANALYSIS_PERSISTENCE_FAILED_CODE,
    )


def analysis_invalid_payload_error() -> TerminalJobError:
    """Return the safe terminal error for an invalid analysis payload."""

    return TerminalJobError(
        ANALYSIS_INVALID_PAYLOAD_MESSAGE,
        code=ANALYSIS_INVALID_PAYLOAD_CODE,
    )


def analysis_invalid_payload_result() -> JobExecutionResult:
    """Return the safe terminal worker result for an invalid analysis payload."""

    return JobExecutionResult(
        outcome=JobOutcome.FAILED,
        failure_class=JobFailureClass.TERMINAL,
        error_code=ANALYSIS_INVALID_PAYLOAD_CODE,
        error_message=ANALYSIS_INVALID_PAYLOAD_MESSAGE,
    )


def validate_analysis_run_payload(payload: object) -> AnalysisRunPayload:
    """Validate a handler-context payload with ``AnalysisRunPayload``.

    Accepts the runtime's frozen ``Mapping`` representation without mutating it.
    Invalid input raises a safe ``TerminalJobError`` with the documented
    ``analysis_invalid_payload`` code and generic message; Pydantic details and
    payload values never appear in the raised error or its traceback chain.
    """

    candidate = dict(payload) if isinstance(payload, Mapping) else payload
    try:
        return AnalysisRunPayload.model_validate(candidate)
    except ValidationError:
        raise analysis_invalid_payload_error() from None


def validate_analysis_run_ownership(
    *,
    session_factory: Callable[[], Session],
    payload: AnalysisRunPayload,
) -> None:
    """Validate M3 ownership for a validated analysis payload.

    Evaluates the existing M3 ownership predicate against current database state
    in one short-lived, read-only session. Denial propagates the established safe
    terminal ``repo_snapshot_access_denied`` error unchanged. The payload is read
    only and never mutated; installation lifecycle (M4) is not checked here.
    """

    session = session_factory()
    try:
        validate_repo_snapshot_ownership_in_session(
            session,
            repository_id=payload.repository_id,
            user_id=payload.user_id,
        )
    finally:
        try:
            session.rollback()
        finally:
            session.close()


def load_analysis_run_snapshot(
    *,
    session_factory: Callable[[], Session],
    payload: AnalysisRunPayload,
) -> RepositoryCodeSnapshot:
    """Load the commit-pinned snapshot for a validated analysis payload.

    Must be called only after ``validate_analysis_run_ownership`` in the eventual
    handler sequence. Uses one short-lived, read-only session for the existing
    ``repository_snapshot_store.get`` call and always rolls back and closes it.
    Missing or corrupt/inconsistent snapshot data maps to the documented safe
    terminal ``analysis_snapshot_missing`` / ``analysis_snapshot_invalid`` errors
    without exposing source, identities, or validation details and without any
    repair, overwrite, or deletion.
    """

    session = session_factory()
    try:
        try:
            snapshot = repository_snapshot_store.get(
                session, payload.repository_id, payload.commit_sha
            )
        except ValidationError:
            raise analysis_snapshot_error(ANALYSIS_SNAPSHOT_INVALID_CODE) from None
        if snapshot is None:
            raise analysis_snapshot_error(ANALYSIS_SNAPSHOT_MISSING_CODE)
        if (
            snapshot.repository_id != payload.repository_id
            or snapshot.commit_sha != payload.commit_sha
        ):
            raise analysis_snapshot_error(ANALYSIS_SNAPSHOT_INVALID_CODE)
        return snapshot
    finally:
        try:
            session.rollback()
        finally:
            session.close()


def resolve_analysis_understanding_service(
    *,
    understanding_service: CodeUnderstandingService | None = None,
) -> CodeUnderstandingService:
    """Select the existing ``CodeUnderstandingService`` instance for analysis.

    Returns an injected instance unchanged, or constructs one default instance
    with ``CodeUnderstandingService()`` when none is supplied. This is a
    dependency-injection seam only: it never calls ``understand_repository_code``.

    Microtask 7 must pass this exact instance into
    ``CodeAnalysisService(understanding_service=...)`` so that
    ``CodeAnalysisService.analyze()`` performs understanding exactly once.
    """

    if understanding_service is not None:
        return understanding_service
    return CodeUnderstandingService()


def execute_analysis_run_engine(
    *,
    snapshot: RepositoryCodeSnapshot,
    understanding_service: CodeUnderstandingService | None = None,
    analysis_service: CodeAnalysisService | None = None,
    config: AnalysisConfig | None = None,
) -> RepositoryAnalysisResult:
    """Run the existing Day 7 analysis engine for one loaded snapshot.

    Must be called only after ``load_analysis_run_snapshot`` has finished its
    short-lived read session (rollback and close) so that analysis runs outside
    any DB transaction. When no ``analysis_service`` is injected, this resolves
    the M6 ``CodeUnderstandingService`` instance and passes that exact object
    into ``CodeAnalysisService(understanding_service=..., persistence=None)``;
    understanding executes exactly once inside ``CodeAnalysisService.analyze()``
    and is never called directly by the handler. An optional validated
    ``config`` is forwarded to ``CodeAnalysisService`` only when supplied, so
    the worker's runtime settings can drive provider selection without changing
    the default constructor-kwargs shape.

    An injected ``analysis_service`` is used as supplied, without replacement or
    mutation, so tests can supply controlled engine instances. The exact
    ``RepositoryAnalysisResult`` returned by ``analyze()`` is returned unchanged
    with its ``complete``, ``partial_static``, or ``failed`` outcome. Engine
    exceptions propagate unchanged; result persistence (M9) and failure
    orchestration (M10) are later microtasks. The handler performs no GitHub
    access, repository retrieval, source execution, or subprocess work of its
    own.
    """

    if analysis_service is None:
        selected_understanding = resolve_analysis_understanding_service(
            understanding_service=understanding_service
        )
        if config is not None:
            analysis_service = CodeAnalysisService(
                config=config,
                understanding_service=selected_understanding,
                persistence=None,
            )
        else:
            analysis_service = CodeAnalysisService(
                understanding_service=selected_understanding,
                persistence=None,
            )
    return analysis_service.analyze(snapshot, request=AnalysisRequest())


def validate_analysis_run_result_consistency(
    *,
    payload: AnalysisRunPayload,
    result: RepositoryAnalysisResult,
) -> RepositoryAnalysisResult:
    """Verify that an M7 result belongs to the exact validated payload identity.

    Requires an actual ``AnalysisRunPayload`` instance and compares the result's
    ``repository_id`` and ``commit_sha`` against the canonical values already
    established by that payload without revalidating or normalizing them. The
    original result is returned unchanged when both identities match; any other
    payload or result object, missing/malformed identity field, or mismatch
    raises a safe terminal ``analysis_input_invalid`` error with a generic
    message and no internal details.
    """

    if not isinstance(payload, AnalysisRunPayload):
        raise analysis_input_invalid_error() from None
    if not isinstance(result, RepositoryAnalysisResult):
        raise analysis_input_invalid_error() from None
    try:
        matches = (
            isinstance(result.repository_id, str)
            and isinstance(result.commit_sha, str)
            and result.repository_id == payload.repository_id
            and result.commit_sha == payload.commit_sha
        )
    except (AttributeError, TypeError, ValueError):
        matches = False
    if not matches:
        raise analysis_input_invalid_error() from None
    return result


def persist_analysis_run_result(
    *,
    session_factory: Callable[[], Session],
    payload: AnalysisRunPayload,
    result: RepositoryAnalysisResult,
    job_id: str,
) -> PersistedAnalysisRun:
    """Persist one M7/M8-validated terminal result with same-job idempotency.

    Reuses M8 consistency validation before opening a short-lived persistence
    session. The caller owns the transaction: this function opens the session
    and begins/commits the transaction; the persistence service performs only
    ORM work and never commits, rolls back, or closes the session. Expensive
    analysis never runs inside this transaction. A replay of the same ``job_id``
    with matching repository and commit identities returns the existing persisted
    run identity without inserting another run or findings. Any persistence or
    identity-integrity failure raises a safe terminal
    ``analysis_persistence_failed`` error with no internal details.
    """

    validated = validate_analysis_run_result_consistency(payload=payload, result=result)
    if (
        not isinstance(job_id, str)
        or not job_id
        or len(job_id) > 36
        or not callable(session_factory)
    ):
        raise analysis_persistence_error() from None
    try:
        with session_factory() as session, session.begin():
            return AnalysisPersistenceService(
                session, session_factory=session_factory
            ).persist_terminal_result(validated, job_id=job_id)
    except AnalysisPersistenceError:
        raise analysis_persistence_error() from None
    except Exception:  # noqa: BLE001 - map any unexpected persistence failure safely
        raise analysis_persistence_error() from None


def analysis_failed_error() -> TerminalJobError:
    """Return the safe terminal error for an analysis execution failure."""

    return TerminalJobError(ANALYSIS_FAILED_MESSAGE, code=ANALYSIS_FAILED_CODE)


def _safe_failed_error_code(value: object) -> str:
    if isinstance(value, str) and value in _SAFE_FAILED_ERROR_CODES:
        return value
    return ANALYSIS_FAILED_CODE


def analysis_failure_error_code(exc: Exception) -> str:
    """Map an analysis-engine failure to a fixed, safe persisted error code.

    Non-engine exceptions are never converted into engine failures: they
    propagate unchanged so the worker runtime retains retry, terminal, and
    lease-loss semantics.
    """

    if isinstance(exc, AnalysisExecutionError):
        return _safe_failed_error_code(exc.analysis_code)
    raise exc


def _naive_utc() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _failed_result_for_payload(
    payload: AnalysisRunPayload,
    *,
    error_code: str,
    github_repo_id: int,
    started_at: datetime,
    completed_at: datetime,
) -> RepositoryAnalysisResult:
    """Build a strictly valid failed terminal result without rerunning analysis."""

    digest = hashlib.sha256(
        canonical_json(
            [
                "codevanta.analysis.failure.v1",
                payload.repository_id,
                payload.commit_sha,
                error_code,
            ]
        ).encode("utf-8")
    ).hexdigest()
    return RepositoryAnalysisResult(
        repository_id=payload.repository_id,
        github_repo_id=github_repo_id,
        commit_sha=payload.commit_sha,
        input_digest=digest,
        understanding_digest=digest,
        outcome="failed",
        findings=[],
        summary=AnalysisSummary(
            files_analyzed=0,
            files_skipped=0,
            files_errored=0,
            raw_finding_count=0,
            validated_finding_count=0,
            analyzers=[],
            provider_name="noop",
        ),
        issues=[AnalysisIssue(code="analysis_failed", message=ANALYSIS_FAILED_MESSAGE)],
        error_message=error_code,
        started_at=started_at,
        completed_at=completed_at,
    )


def handle_analysis_failure(
    *,
    session_factory: Callable[[], Session],
    payload: AnalysisRunPayload,
    job_id: str,
    failure: Exception | None = None,
    result: RepositoryAnalysisResult | None = None,
    github_repo_id: int = 1,
    started_at: datetime | None = None,
    clock: Callable[[], datetime] | None = None,
) -> PersistedAnalysisRun:
    """Construct and atomically persist a valid failed terminal analysis result.

    Only an engine-produced failed ``RepositoryAnalysisResult`` or an
    ``AnalysisExecutionError`` may create a failed ``AnalysisRun``. Worker
    runtime errors (``RetryableJobError``, ``LeaseLostError``,
    ``TerminalJobError``) and unknown exceptions propagate unchanged without
    persistence, preserving runtime retry/no-transition semantics. Exactly one
    of ``result`` or ``failure`` is required.

    Reuses M8 identity validation and M9 idempotent persistence without
    re-running repository retrieval, understanding, or analysis. Only fixed
    ``AnalysisIssueCode`` values are ever stored in
    ``analysis_runs.error_message``; no exception text, credential, or source
    content enters the result. A persistence failure raises the safe
    ``analysis_persistence_failed`` error from M9, distinct from an engine
    ``analysis_failed`` outcome, and is never reported as successful failure
    recording. ``github_repo_id`` only satisfies the in-memory result schema
    (default 1 when unavailable) and is never persisted; digests are derived
    solely from the validated payload identity.
    """

    # Propagate worker-runtime and unknown errors before any validation or DB
    # work, even when an engine result was supplied alongside the exception.
    if failure is not None and not isinstance(failure, AnalysisExecutionError):
        raise failure
    if (result is None) == (failure is None):
        raise analysis_failed_error() from None

    if not isinstance(payload, AnalysisRunPayload):
        raise analysis_invalid_payload_error() from None
    if (
        not callable(session_factory)
        or not isinstance(job_id, str)
        or not job_id
        or len(job_id) > 36
        or type(github_repo_id) is not int
        or github_repo_id < 1
    ):
        raise analysis_persistence_error() from None

    now = clock() if clock is not None else _naive_utc()
    if not isinstance(now, datetime) or now.tzinfo is not None:
        raise analysis_failed_error() from None
    start = started_at if started_at is not None else now
    if not isinstance(start, datetime) or start.tzinfo is not None:
        raise analysis_failed_error() from None

    if result is not None:
        validated = validate_analysis_run_result_consistency(
            payload=payload, result=result
        )
        if validated.outcome != "failed":
            raise analysis_failed_error() from None
        failed_result = validated.model_copy(
            update={
                "findings": [],
                "error_message": _safe_failed_error_code(validated.error_message),
            }
        )
    else:
        failed_result = _failed_result_for_payload(
            payload,
            error_code=analysis_failure_error_code(failure),
            github_repo_id=github_repo_id,
            started_at=start,
            completed_at=now,
        )

    try:
        return persist_analysis_run_result(
            session_factory=session_factory,
            payload=payload,
            result=failed_result,
            job_id=job_id,
        )
    except (TerminalJobError, RetryableJobError, LeaseLostError):
        raise
    except Exception:  # noqa: BLE001 - never leak persistence internals
        raise analysis_persistence_error() from None


class AnalysisRunHandler:
    """Production ``analysis_run`` handler for the worker runtime.

    Orchestrates the existing M1-M10 boundaries in contract order without
    duplicating validation, engine, persistence, or failure-mapping logic:

    1. defensively validate the claimed job payload (M2/M4 commit SHA rules);
    2. validate repository ownership in a short read session (M3);
    3. load the exact commit-pinned snapshot in a second short read session (M5);
    4. run the Day 6/7 engine with no DB session or transaction held (M6/M7);
    5. validate result identity and persist one terminal ``AnalysisRun`` with
       same-job idempotency (M8/M9), recording engine-produced failed results
       without findings through M10.

    Construction is side-effect free. Optional keyword dependencies allow tests
    to inject a controlled ``CodeUnderstandingService`` or ``CodeAnalysisService``
    without touching production defaults. Safe ``TerminalJobError`` /
    ``RetryableJobError``, ``LeaseLostError``, and unknown exceptions propagate
    unchanged so the worker runtime retains its classification, retry, and
    lease-fencing semantics. This handler never writes ``jobs`` rows.
    """

    job_type: str = "analysis_run"

    def __init__(
        self,
        *,
        understanding_service: CodeUnderstandingService | None = None,
        analysis_service: CodeAnalysisService | None = None,
    ) -> None:
        self._understanding_service = understanding_service
        self._analysis_service = analysis_service

    def run(self, context: JobExecutionContext) -> JobExecutionResult:
        """Execute one claimed ``analysis_run`` job and return a worker result."""

        if not isinstance(context, JobExecutionContext):
            raise TypeError("context must be a JobExecutionContext")

        job = context.job
        payload = validate_analysis_run_payload(job.payload)

        validate_analysis_run_ownership(
            session_factory=context.session_factory,
            payload=payload,
        )
        snapshot = load_analysis_run_snapshot(
            session_factory=context.session_factory,
            payload=payload,
        )

        try:
            result = execute_analysis_run_engine(
                snapshot=snapshot,
                understanding_service=self._understanding_service,
                analysis_service=self._analysis_service,
                config=analysis_config_from_settings(context.settings),
            )
        except AnalysisExecutionError as exc:
            handle_analysis_failure(
                session_factory=context.session_factory,
                payload=payload,
                job_id=job.job_id,
                failure=exc,
                started_at=job.started_at,
                clock=context.clock,
            )
            return JobExecutionResult(outcome=JobOutcome.SUCCEEDED)

        if result.outcome == "failed":
            handle_analysis_failure(
                session_factory=context.session_factory,
                payload=payload,
                job_id=job.job_id,
                result=result,
                started_at=job.started_at,
                clock=context.clock,
            )
            return JobExecutionResult(outcome=JobOutcome.SUCCEEDED)

        persist_analysis_run_result(
            session_factory=context.session_factory,
            payload=payload,
            result=result,
            job_id=job.job_id,
        )
        return JobExecutionResult(outcome=JobOutcome.SUCCEEDED)


__all__ = [
    "ANALYSIS_FAILED_CODE",
    "ANALYSIS_FAILED_MESSAGE",
    "ANALYSIS_INPUT_INVALID_CODE",
    "ANALYSIS_INPUT_INVALID_MESSAGE",
    "ANALYSIS_INVALID_PAYLOAD_CODE",
    "ANALYSIS_INVALID_PAYLOAD_MESSAGE",
    "ANALYSIS_PERSISTENCE_FAILED_CODE",
    "ANALYSIS_PERSISTENCE_MESSAGE",
    "ANALYSIS_SNAPSHOT_INVALID_CODE",
    "ANALYSIS_SNAPSHOT_MESSAGE",
    "ANALYSIS_SNAPSHOT_MISSING_CODE",
    "AnalysisRunHandler",
    "analysis_failed_error",
    "analysis_failure_error_code",
    "analysis_input_invalid_error",
    "analysis_invalid_payload_error",
    "analysis_invalid_payload_result",
    "analysis_persistence_error",
    "analysis_snapshot_error",
    "execute_analysis_run_engine",
    "handle_analysis_failure",
    "load_analysis_run_snapshot",
    "persist_analysis_run_result",
    "resolve_analysis_understanding_service",
    "validate_analysis_run_ownership",
    "validate_analysis_run_payload",
    "validate_analysis_run_result_consistency",
]
