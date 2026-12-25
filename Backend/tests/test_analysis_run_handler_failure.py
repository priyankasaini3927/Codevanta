"""Focused Microtask 10 tests for the failed-analysis recording path.

Uses isolated scratch SQLite databases with the real ``AnalysisRun`` and
``Finding`` models. Analysis, understanding, GitHub, and snapshot work are
forbidden; only the failure-recording and persistence boundary is exercised.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import get_args

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.database.base import Base
from app.models.analysis_run import AnalysisRun
from app.models.finding import Finding
from app.schemas.analysis import (
    AnalysisIssue,
    AnalysisIssueCode,
    AnalysisSummary,
    RepositoryAnalysisResult,
    ValidatedFinding,
)
from app.schemas.job import AnalysisRunPayload
from app.services import (
    analysis_persistence_service,
    github_api_client,
    repository_snapshot_store,
)
from app.services.code_analysis_service import (
    AnalysisExecutionError,
    CodeAnalysisService,
)
from app.services.code_understanding_service import CodeUnderstandingService
from app.worker import analysis_run_handler
from app.worker.errors import (
    LeaseLostError,
    RetryableJobError,
    TerminalJobError,
    validate_error_code,
    validate_error_message,
)
from app.worker.repo_snapshot_ownership import (
    validate_repo_snapshot_ownership_in_session,
)
from app.worker.timeout import EXECUTION_TIMEOUT_ERROR_CODE

REPO_ID = "11111111-1111-4111-8111-111111111111"
USER_ID = "33333333-3333-4333-8333-333333333333"
COMMIT_SHA = "a" * 40
JOB_ID = "44444444-4444-4444-8444-444444444444"
OTHER_JOB_ID = "55555555-5555-4555-8555-555555555555"
SECRET_DETAIL = "ghp_SUPERSECRET_TOKEN_DO_NOT_LEAK_99887766"
LEAK_FRAGMENTS = (
    SECRET_DETAIL,
    "token=",
    "IntegrityError",
    "OperationalError",
    "RuntimeError",
    "INSERT",
    "analysis_runs",
    REPO_ID,
    COMMIT_SHA,
    JOB_ID,
)
WORKER_ONLY_ERROR_CODES = (
    EXECUTION_TIMEOUT_ERROR_CODE,
    "analysis_persistence_unavailable",
    "analysis_invalid_payload",
    "analysis_snapshot_missing",
    "analysis_snapshot_invalid",
    "analysis_persistence_failed",
    "handler_error",
    "repo_snapshot_store_unavailable",
    f"bad_code_{SECRET_DETAIL}",
)


@pytest.fixture()
def session_factory() -> sessionmaker[Session]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[AnalysisRun.__table__, Finding.__table__])
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    yield factory
    engine.dispose()


def _payload() -> AnalysisRunPayload:
    return AnalysisRunPayload.model_validate(
        {"repository_id": REPO_ID, "user_id": USER_ID, "commit_sha": COMMIT_SHA}
    )


def _forbid_non_persistence_work(monkeypatch: pytest.MonkeyPatch) -> None:
    def _unexpected(*_args, **_kwargs):
        raise AssertionError("M10 failure path must not perform analysis work")

    monkeypatch.setattr(CodeAnalysisService, "analyze", _unexpected)
    monkeypatch.setattr(
        CodeUnderstandingService, "understand_repository_code", _unexpected
    )
    monkeypatch.setattr(github_api_client.GitHubApiClient, "get_json", _unexpected)
    monkeypatch.setattr(github_api_client.GitHubApiClient, "_send", _unexpected)
    monkeypatch.setattr(repository_snapshot_store, "get", _unexpected)
    monkeypatch.setattr(repository_snapshot_store, "save_if_absent", _unexpected)
    monkeypatch.setattr(
        analysis_run_handler, "validate_analysis_run_ownership", _unexpected
    )
    monkeypatch.setattr(analysis_run_handler, "load_analysis_run_snapshot", _unexpected)
    monkeypatch.setattr(analysis_run_handler, "execute_analysis_run_engine", _unexpected)


def _assert_no_rows(session_factory: sessionmaker[Session]) -> None:
    with session_factory() as session:
        assert list(session.scalars(select(AnalysisRun)).all()) == []
        assert list(session.scalars(select(Finding)).all()) == []


def _assert_safe_failure(exc_info: pytest.ExceptionInfo[TerminalJobError]) -> None:
    error = exc_info.value
    assert isinstance(error, TerminalJobError)
    assert error.code == analysis_run_handler.ANALYSIS_PERSISTENCE_FAILED_CODE
    assert error.code == "analysis_persistence_failed"
    assert error.message == analysis_run_handler.ANALYSIS_PERSISTENCE_MESSAGE
    assert error.message == "Analysis results could not be persisted."
    assert validate_error_code(error.code) == error.code
    assert validate_error_message(error.message) == error.message
    assert error.__cause__ is None
    rendered = " ".join((str(error), repr(error), error.code, error.message))
    for fragment in LEAK_FRAGMENTS:
        assert fragment not in rendered


def _finding(fingerprint: str) -> ValidatedFinding:
    return ValidatedFinding(
        repository_id=REPO_ID,
        source="ruff",
        rule_id="S105",
        title="S105",
        description="A deterministic finding.",
        file_path="pkg/a.py",
        line_number=1,
        severity="medium",
        category="security",
        confidence="medium",
        evidence_excerpt_redacted="",
        evidence_digest="",
        fingerprint=fingerprint,
        symbol_qualified_name=None,
        location_key='["line_bucket",0,1]',
        location_source="line_bucket",
        final_severity="medium",
        final_category="security",
        validation_notes=[],
    )


def _failed_result(
    error_message: str | None = "static_analysis_unavailable",
) -> RepositoryAnalysisResult:
    now = datetime.now(UTC).replace(tzinfo=None)
    return RepositoryAnalysisResult(
        repository_id=REPO_ID,
        github_repo_id=42,
        commit_sha=COMMIT_SHA,
        input_digest="c" * 64,
        understanding_digest="d" * 64,
        outcome="failed",
        findings=[_finding("a" * 64)],
        summary=AnalysisSummary(
            files_analyzed=1,
            files_skipped=0,
            files_errored=0,
            raw_finding_count=1,
            validated_finding_count=1,
            analyzers=[],
            provider_name="noop",
        ),
        issues=[AnalysisIssue(code="static_analysis_unavailable", message="Unavailable.")],
        error_message=error_message,
        started_at=now,
        completed_at=now,
    )


def test_engine_failed_result_persists_failed_run_without_findings(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    identity = analysis_run_handler.handle_analysis_failure(
        session_factory=session_factory,
        payload=_payload(),
        job_id=JOB_ID,
        result=_failed_result(),
    )

    assert identity.job_id == JOB_ID
    assert identity.repository_id == REPO_ID
    assert identity.commit_sha == COMMIT_SHA
    assert identity.status == "failed"
    with session_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
        findings = list(session.scalars(select(Finding)).all())
    assert len(runs) == 1
    assert runs[0].id == identity.id
    assert runs[0].job_id == JOB_ID
    assert runs[0].repository_id == REPO_ID
    assert runs[0].commit_sha == COMMIT_SHA
    assert runs[0].status == "failed"
    assert runs[0].error_message == "static_analysis_unavailable"
    assert findings == []


def test_engine_failed_result_never_persists_unsafe_error_text(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    identity = analysis_run_handler.handle_analysis_failure(
        session_factory=session_factory,
        payload=_payload(),
        job_id=JOB_ID,
        result=_failed_result(error_message=f"ruff failed with {SECRET_DETAIL}"),
    )

    assert identity.status == "failed"
    with session_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
    assert len(runs) == 1
    assert runs[0].error_message == "analysis_failed"
    assert SECRET_DETAIL not in (runs[0].error_message or "")


@pytest.mark.parametrize(
    ("failure", "expected_code"),
    [
        (AnalysisExecutionError("static_analysis_unavailable"), "static_analysis_unavailable"),
        (AnalysisExecutionError("provider_unavailable"), "provider_unavailable"),
        (AnalysisExecutionError(f"token={SECRET_DETAIL}"), "analysis_failed"),
    ],
)
def test_analysis_execution_error_constructs_and_persists_valid_failed_result(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    failure: AnalysisExecutionError,
    expected_code: str,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    now = datetime.now(UTC).replace(tzinfo=None)

    identity = analysis_run_handler.handle_analysis_failure(
        session_factory=session_factory,
        payload=_payload(),
        job_id=JOB_ID,
        failure=failure,
        github_repo_id=42,
        started_at=now,
        clock=lambda: now,
    )

    assert identity.job_id == JOB_ID
    assert identity.repository_id == REPO_ID
    assert identity.commit_sha == COMMIT_SHA
    assert identity.status == "failed"
    with session_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
        findings = list(session.scalars(select(Finding)).all())
    assert len(runs) == 1
    assert runs[0].id == identity.id
    assert runs[0].status == "failed"
    assert runs[0].error_message == expected_code
    assert runs[0].started_at == now
    assert runs[0].completed_at == now
    assert findings == []


@pytest.mark.parametrize("with_result", [False, True])
@pytest.mark.parametrize(
    "failure",
    [
        RetryableJobError(
            "Worker job failed with a retryable error.",
            code="analysis_persistence_unavailable",
        ),
        RetryableJobError(
            "Worker job failed with a retryable error.",
            code=EXECUTION_TIMEOUT_ERROR_CODE,
        ),
        LeaseLostError(),
    ],
)
def test_retryable_and_lease_lost_errors_propagate_unchanged_without_persistence(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception,
    with_result: bool,
) -> None:
    _forbid_non_persistence_work(monkeypatch)

    with pytest.raises(type(failure)) as exc_info:
        analysis_run_handler.handle_analysis_failure(
            session_factory=session_factory,
            payload=_payload(),
            job_id=JOB_ID,
            failure=failure,
            result=_failed_result() if with_result else None,
        )

    assert exc_info.value is failure
    _assert_no_rows(session_factory)


@pytest.mark.parametrize(
    ("result", "failure"),
    [
        (_failed_result(), AnalysisExecutionError("static_analysis_unavailable")),
        (None, None),
    ],
)
def test_both_or_neither_failure_input_is_rejected_without_persistence(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    result: RepositoryAnalysisResult | None,
    failure: AnalysisExecutionError | None,
) -> None:
    _forbid_non_persistence_work(monkeypatch)

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.handle_analysis_failure(
            session_factory=session_factory,
            payload=_payload(),
            job_id=JOB_ID,
            result=result,
            failure=failure,
        )

    assert exc_info.value.code == analysis_run_handler.ANALYSIS_FAILED_CODE
    assert exc_info.value.message == analysis_run_handler.ANALYSIS_FAILED_MESSAGE
    assert exc_info.value.__cause__ is None
    _assert_no_rows(session_factory)


@pytest.mark.parametrize("with_result", [False, True])
@pytest.mark.parametrize(
    "code",
    [
        "analysis_snapshot_missing",
        "analysis_snapshot_invalid",
        "analysis_persistence_failed",
        "analysis_input_invalid",
        "analysis_invalid_payload",
        "analysis_failed",
    ],
)
def test_terminal_job_error_propagates_unchanged_without_persistence(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    code: str,
    with_result: bool,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    failure = TerminalJobError("Analysis run failed.", code=code)

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.handle_analysis_failure(
            session_factory=session_factory,
            payload=_payload(),
            job_id=JOB_ID,
            failure=failure,
            result=_failed_result() if with_result else None,
        )

    assert exc_info.value is failure
    _assert_no_rows(session_factory)


@pytest.mark.parametrize("with_result", [False, True])
@pytest.mark.parametrize(
    "failure",
    [
        RuntimeError(f"token={SECRET_DETAIL}"),
        ValueError("unexpected engine failure"),
    ],
)
def test_unknown_exception_propagates_unchanged_without_persistence(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception,
    with_result: bool,
) -> None:
    _forbid_non_persistence_work(monkeypatch)

    with pytest.raises(type(failure)) as exc_info:
        analysis_run_handler.handle_analysis_failure(
            session_factory=session_factory,
            payload=_payload(),
            job_id=JOB_ID,
            failure=failure,
            result=_failed_result() if with_result else None,
        )

    assert exc_info.value is failure
    _assert_no_rows(session_factory)


@pytest.mark.parametrize("code", WORKER_ONLY_ERROR_CODES)
def test_worker_only_error_codes_never_enter_analysis_run_error_message(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    code: str,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    assert code not in analysis_run_handler._SAFE_FAILED_ERROR_CODES

    identity = analysis_run_handler.handle_analysis_failure(
        session_factory=session_factory,
        payload=_payload(),
        job_id=JOB_ID,
        result=_failed_result(error_message=code),
    )

    assert identity.status == "failed"
    with session_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
    assert len(runs) == 1
    assert runs[0].error_message == "analysis_failed"
    assert code not in (runs[0].error_message or "")


@pytest.mark.parametrize("code", WORKER_ONLY_ERROR_CODES[:6])
def test_worker_only_engine_exception_codes_are_sanitized(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    code: str,
) -> None:
    _forbid_non_persistence_work(monkeypatch)

    identity = analysis_run_handler.handle_analysis_failure(
        session_factory=session_factory,
        payload=_payload(),
        job_id=JOB_ID,
        failure=AnalysisExecutionError(code),
    )

    assert identity.status == "failed"
    with session_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
    assert len(runs) == 1
    assert runs[0].error_message == "analysis_failed"


def test_failed_analysis_replay_is_idempotent_and_distinct_jobs_are_independent(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    first = analysis_run_handler.handle_analysis_failure(
        session_factory=session_factory,
        payload=_payload(),
        job_id=JOB_ID,
        failure=AnalysisExecutionError("static_analysis_unavailable"),
    )
    replay = analysis_run_handler.handle_analysis_failure(
        session_factory=session_factory,
        payload=_payload(),
        job_id=JOB_ID,
        failure=AnalysisExecutionError("provider_unavailable"),
    )
    other = analysis_run_handler.handle_analysis_failure(
        session_factory=session_factory,
        payload=_payload(),
        job_id=OTHER_JOB_ID,
        result=_failed_result(),
    )

    assert replay == first
    assert other.id != first.id
    assert other.status == "failed"
    with session_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
        findings = list(session.scalars(select(Finding)).all())
    assert len(runs) == 2
    assert {run.job_id for run in runs} == {JOB_ID, OTHER_JOB_ID}
    assert findings == []


@pytest.mark.parametrize(
    "persistence_exc",
    [
        analysis_run_handler.analysis_persistence_error(),
        IntegrityError("INSERT INTO analysis_runs ...", {}, RuntimeError(SECRET_DETAIL)),
        OperationalError("INSERT INTO analysis_runs ...", {}, RuntimeError(SECRET_DETAIL)),
    ],
)
def test_persistence_failure_is_distinguishable_and_never_silently_recorded(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    persistence_exc: Exception,
) -> None:
    _forbid_non_persistence_work(monkeypatch)

    def _failing_persist(**_kwargs):
        raise persistence_exc

    monkeypatch.setattr(
        analysis_run_handler, "persist_analysis_run_result", _failing_persist
    )

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.handle_analysis_failure(
            session_factory=session_factory,
            payload=_payload(),
            job_id=JOB_ID,
            failure=AnalysisExecutionError("analysis_failed"),
        )

    _assert_safe_failure(exc_info)
    assert exc_info.value.code != analysis_run_handler.ANALYSIS_FAILED_CODE
    assert exc_info.value.code != analysis_run_handler.analysis_failed_error().code
    _assert_no_rows(session_factory)


def test_non_failed_result_is_rejected_without_persistence(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    result = _failed_result()
    object.__setattr__(result, "outcome", "complete")

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.handle_analysis_failure(
            session_factory=session_factory,
            payload=_payload(),
            job_id=JOB_ID,
            result=result,
        )

    assert exc_info.value.code == analysis_run_handler.ANALYSIS_FAILED_CODE
    assert exc_info.value.message == analysis_run_handler.ANALYSIS_FAILED_MESSAGE
    assert exc_info.value.__cause__ is None
    _assert_no_rows(session_factory)


def test_invalid_identity_is_rejected_before_persistence(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    wrong_commit_result = _failed_result()
    object.__setattr__(wrong_commit_result, "commit_sha", "b" * 40)

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.handle_analysis_failure(
            session_factory=session_factory,
            payload=_payload(),
            job_id=JOB_ID,
            result=wrong_commit_result,
        )

    assert exc_info.value.code == analysis_run_handler.ANALYSIS_INPUT_INVALID_CODE
    assert exc_info.value.__cause__ is None
    with pytest.raises(TerminalJobError) as payload_exc:
        analysis_run_handler.handle_analysis_failure(
            session_factory=session_factory,
            payload={"commit_sha": "main"},  # type: ignore[arg-type]
            job_id=JOB_ID,
            failure=AnalysisExecutionError("analysis_failed"),
        )
    assert payload_exc.value.code == analysis_run_handler.ANALYSIS_INVALID_PAYLOAD_CODE
    _assert_no_rows(session_factory)


@pytest.mark.parametrize("signal_exc", [KeyboardInterrupt, SystemExit])
def test_base_exception_signals_are_never_swallowed(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    signal_exc: type[BaseException],
) -> None:
    _forbid_non_persistence_work(monkeypatch)

    def _interrupted_factory():
        raise signal_exc

    with pytest.raises(signal_exc):
        analysis_run_handler.handle_analysis_failure(
            session_factory=_interrupted_factory,
            payload=_payload(),
            job_id=JOB_ID,
            failure=AnalysisExecutionError("analysis_failed"),
        )


def test_m10_safe_taxonomy_and_m1_to_m9_boundaries_remain_unchanged() -> None:
    assert analysis_run_handler.ANALYSIS_FAILED_CODE == "analysis_failed"
    assert analysis_run_handler.ANALYSIS_FAILED_MESSAGE == "Analysis run failed."
    failed_error = analysis_run_handler.analysis_failed_error()
    assert isinstance(failed_error, TerminalJobError)
    assert failed_error.code == "analysis_failed"
    assert failed_error.message == "Analysis run failed."
    assert failed_error.__cause__ is None
    assert (
        analysis_run_handler.analysis_failure_error_code(
            AnalysisExecutionError("static_analysis_unavailable")
        )
        == "static_analysis_unavailable"
    )
    assert analysis_run_handler._SAFE_FAILED_ERROR_CODES == (
        frozenset(get_args(AnalysisIssueCode)) - {"analysis_persistence_failed"}
    )
    for code in WORKER_ONLY_ERROR_CODES:
        assert code not in analysis_run_handler._SAFE_FAILED_ERROR_CODES
    assert (
        analysis_run_handler.ANALYSIS_PERSISTENCE_FAILED_CODE
        == "analysis_persistence_failed"
    )
    assert (
        analysis_run_handler.ANALYSIS_PERSISTENCE_MESSAGE
        == "Analysis results could not be persisted."
    )
    assert analysis_run_handler.ANALYSIS_INVALID_PAYLOAD_CODE == "analysis_invalid_payload"
    assert analysis_run_handler.ANALYSIS_SNAPSHOT_MISSING_CODE == "analysis_snapshot_missing"
    assert analysis_run_handler.ANALYSIS_SNAPSHOT_INVALID_CODE == "analysis_snapshot_invalid"
    assert analysis_run_handler.ANALYSIS_INPUT_INVALID_CODE == "analysis_input_invalid"
    assert (
        analysis_run_handler.validate_repo_snapshot_ownership_in_session
        is validate_repo_snapshot_ownership_in_session
    )
    assert analysis_run_handler.repository_snapshot_store.get is repository_snapshot_store.get
    assert analysis_persistence_service.AnalysisPersistenceService.persist_terminal_result
