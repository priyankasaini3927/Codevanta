"""Payload, M3 ownership, and Day 5 snapshot boundaries for ``analysis_run``.

This module reuses the existing ``app.schemas.job.AnalysisRunPayload`` model as
the single payload contract and converts invalid inputs into the documented safe
terminal ``analysis_invalid_payload`` failure. Ownership authorization delegates
to the existing M3 predicate without duplicating its checks, and snapshot
retrieval delegates to ``app.services.repository_snapshot_store.get``.

The eventual handler execution sequence must call ``validate_analysis_run_ownership``
before ``load_analysis_run_snapshot``. This module does not perform M4 lifecycle
validation, GitHub/ref resolution, result persistence, or any job lifecycle
writes; Microtask 7 delegates analysis execution to the existing
``CodeAnalysisService`` without duplicating the analysis engine, and Microtask 8
validates that its result matches the exact validated payload identity.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.schemas.analysis import AnalysisRequest, RepositoryAnalysisResult
from app.schemas.job import AnalysisRunPayload
from app.schemas.repository_code import RepositoryCodeSnapshot
from app.services import repository_snapshot_store
from app.services.code_analysis_service import CodeAnalysisService
from app.services.code_understanding_service import CodeUnderstandingService
from app.worker.contracts import JobExecutionResult, JobFailureClass, JobOutcome
from app.worker.errors import TerminalJobError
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


def analysis_snapshot_error(code: str) -> TerminalJobError:
    """Return the safe terminal error for a missing or invalid analysis snapshot."""

    return TerminalJobError(ANALYSIS_SNAPSHOT_MESSAGE, code=code)


def analysis_input_invalid_error() -> TerminalJobError:
    """Return the safe terminal error for invalid analysis input consistency."""

    return TerminalJobError(
        ANALYSIS_INPUT_INVALID_MESSAGE,
        code=ANALYSIS_INPUT_INVALID_CODE,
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
) -> RepositoryAnalysisResult:
    """Run the existing Day 7 analysis engine for one loaded snapshot.

    Must be called only after ``load_analysis_run_snapshot`` has finished its
    short-lived read session (rollback and close) so that analysis runs outside
    any DB transaction. When no ``analysis_service`` is injected, this resolves
    the M6 ``CodeUnderstandingService`` instance and passes that exact object
    into ``CodeAnalysisService(understanding_service=..., persistence=None)``;
    understanding executes exactly once inside ``CodeAnalysisService.analyze()``
    and is never called directly by the handler.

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


__all__ = [
    "ANALYSIS_INPUT_INVALID_CODE",
    "ANALYSIS_INPUT_INVALID_MESSAGE",
    "ANALYSIS_INVALID_PAYLOAD_CODE",
    "ANALYSIS_INVALID_PAYLOAD_MESSAGE",
    "ANALYSIS_SNAPSHOT_INVALID_CODE",
    "ANALYSIS_SNAPSHOT_MESSAGE",
    "ANALYSIS_SNAPSHOT_MISSING_CODE",
    "analysis_input_invalid_error",
    "analysis_invalid_payload_error",
    "analysis_invalid_payload_result",
    "analysis_snapshot_error",
    "execute_analysis_run_engine",
    "load_analysis_run_snapshot",
    "resolve_analysis_understanding_service",
    "validate_analysis_run_ownership",
    "validate_analysis_run_payload",
    "validate_analysis_run_result_consistency",
]
