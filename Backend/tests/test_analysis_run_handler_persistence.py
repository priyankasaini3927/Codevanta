"""Focused Microtask 9 tests for terminal persistence and job-level idempotency.

Uses isolated scratch SQLite databases with the real ``AnalysisRun`` and
``Finding`` models. Expensive analysis, GitHub, and snapshot work are forbidden;
only the persistence boundary is exercised. Real-MySQL coverage lives in
``tests/test_analysis_run_handler_persistence_mysql.py``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock

import pytest
from pymysql.err import IntegrityError as PyMySQLIntegrityError
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.dialects import mysql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.database.base import Base
from app.models.analysis_run import AnalysisRun
from app.models.finding import Finding
from app.schemas.analysis import (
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
from app.services.analysis_persistence_service import (
    ANALYSIS_STATUS_FAILED,
    ANALYSIS_STATUS_SUCCEEDED,
    FINDING_STATUS_OPEN,
    AnalysisPersistenceError,
    AnalysisPersistenceService,
    PersistedAnalysisRun,
    _is_job_id_unique_conflict,
)
from app.services.code_analysis_service import CodeAnalysisService
from app.services.code_understanding_service import CodeUnderstandingService
from app.worker import analysis_run_handler
from app.worker.errors import (
    TerminalJobError,
    validate_error_code,
    validate_error_message,
)

REPO_ID = "11111111-1111-4111-8111-111111111111"
OTHER_REPO_ID = "22222222-2222-4222-8222-222222222222"
USER_ID = "33333333-3333-4333-8333-333333333333"
COMMIT_SHA = "a" * 40
OTHER_COMMIT_SHA = "b" * 40
JOB_ID = "44444444-4444-4444-8444-444444444444"
OTHER_JOB_ID = "55555555-5555-4555-8555-555555555555"
EXISTING_RUN_ID = "66666666-6666-4666-8666-666666666666"
SECRET_DETAIL = "SECRET_SQL_DETAIL_DO_NOT_LEAK_99887766"
LEAK_FRAGMENTS = (
    REPO_ID,
    OTHER_REPO_ID,
    USER_ID,
    COMMIT_SHA,
    OTHER_COMMIT_SHA,
    JOB_ID,
    OTHER_JOB_ID,
    EXISTING_RUN_ID,
    SECRET_DETAIL,
    "IntegrityError",
    "OperationalError",
    "RuntimeError",
    "analysis_runs",
    "select(",
    "INSERT",
)


@pytest.fixture()
def session_factory() -> sessionmaker[Session]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine, tables=[AnalysisRun.__table__, Finding.__table__])
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    yield factory
    engine.dispose()


def _payload() -> AnalysisRunPayload:
    return AnalysisRunPayload.model_validate(
        {"repository_id": REPO_ID, "user_id": USER_ID, "commit_sha": COMMIT_SHA}
    )


def _finding(fingerprint: str) -> ValidatedFinding:
    return ValidatedFinding(
        repository_id=REPO_ID,
        source="ruff",
        rule_id="S105",
        title="S105",
        description="A deterministic persisted finding.",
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


def _result(
    *,
    outcome: str = "complete",
    findings: list[ValidatedFinding] | None = None,
    commit_sha: str = COMMIT_SHA,
    error_message: str | None = None,
) -> RepositoryAnalysisResult:
    now = datetime.now(UTC).replace(tzinfo=None)
    selected = (
        findings if findings is not None else [_finding("a" * 64), _finding("b" * 64)]
    )
    return RepositoryAnalysisResult(
        repository_id=REPO_ID,
        github_repo_id=42,
        commit_sha=commit_sha,
        input_digest="c" * 64,
        understanding_digest="d" * 64,
        outcome=outcome,  # type: ignore[arg-type]
        findings=selected,
        summary=AnalysisSummary(
            files_analyzed=1,
            files_skipped=0,
            files_errored=0,
            raw_finding_count=len(selected),
            validated_finding_count=len(selected),
            analyzers=[],
            provider_name="noop",
        ),
        issues=[],
        error_message=error_message,
        started_at=now,
        completed_at=now,
    )


def _forbid_non_persistence_work(monkeypatch: pytest.MonkeyPatch) -> None:
    def _unexpected(*_args, **_kwargs):
        raise AssertionError("M9 persistence boundary must not perform analysis work")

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
    monkeypatch.setattr(
        analysis_run_handler, "execute_analysis_run_engine", _unexpected
    )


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


def _insert_run(
    session_factory: sessionmaker[Session],
    *,
    run_id: str = EXISTING_RUN_ID,
    job_id: str | None = JOB_ID,
    repository_id: str = REPO_ID,
    commit_sha: str = COMMIT_SHA,
    status: str = ANALYSIS_STATUS_SUCCEEDED,
) -> None:
    with session_factory() as session, session.begin():
        session.add(
            AnalysisRun(
                id=run_id,
                job_id=job_id,
                repository_id=repository_id,
                commit_sha=commit_sha,
                status=status,
                trigger_type="manual",
                started_at=datetime.now(UTC).replace(tzinfo=None),
                completed_at=datetime.now(UTC).replace(tzinfo=None),
                error_message=None,
            )
        )


def _force_lookup_job_id(
    monkeypatch: pytest.MonkeyPatch,
    *,
    existing_run_id: str,
    lookup_job_id: str,
) -> None:
    """Force a uniqueness conflict and steer the recovery lookup to a chosen job."""

    monkeypatch.setattr(analysis_persistence_service, "uuid4", lambda: existing_run_id)
    original_select = analysis_persistence_service.select

    def _select(entity: Any, *args: Any, **kwargs: Any):
        if entity is AnalysisRun and not args and not kwargs:
            return original_select(AnalysisRun).where(
                AnalysisRun.job_id == lookup_job_id
            )
        return original_select(entity, *args, **kwargs)

    monkeypatch.setattr(analysis_persistence_service, "select", _select)


def _miss_first_job_lookup(
    monkeypatch: pytest.MonkeyPatch, *, job_id: str = JOB_ID
) -> None:
    """Simulate a concurrent winner committing after the pre-insert lookup."""

    real_load = AnalysisPersistenceService._load_existing_run_for_job
    missed = False

    def _load(
        self: AnalysisPersistenceService, jid: str, *, for_update: bool
    ) -> AnalysisRun | None:
        nonlocal missed
        if not missed and jid == job_id:
            missed = True
            return None
        return real_load(self, jid, for_update=for_update)

    monkeypatch.setattr(
        AnalysisPersistenceService, "_load_existing_run_for_job", _load
    )


def test_complete_result_persists_run_and_findings_atomically(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    result = _result(outcome="complete")

    identity = analysis_run_handler.persist_analysis_run_result(
        session_factory=session_factory,
        payload=_payload(),
        result=result,
        job_id=JOB_ID,
    )

    assert isinstance(identity, PersistedAnalysisRun)
    assert identity.job_id == JOB_ID
    assert identity.repository_id == REPO_ID
    assert identity.commit_sha == COMMIT_SHA
    assert identity.status == ANALYSIS_STATUS_SUCCEEDED
    assert result.summary.persisted_finding_count == 2
    with session_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
        findings = list(session.scalars(select(Finding)).all())
    assert len(runs) == 1
    assert runs[0].id == identity.id
    assert runs[0].job_id == JOB_ID
    assert runs[0].status == ANALYSIS_STATUS_SUCCEEDED
    assert runs[0].error_message is None
    assert len(findings) == 2
    assert {finding.fingerprint for finding in findings} == {"a" * 64, "b" * 64}
    assert all(finding.analysis_id == identity.id for finding in findings)
    assert all(finding.status == FINDING_STATUS_OPEN for finding in findings)


def test_partial_static_result_persists_succeeded_run_and_findings(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    result = _result(outcome="partial_static", findings=[_finding("e" * 64)])

    identity = analysis_run_handler.persist_analysis_run_result(
        session_factory=session_factory,
        payload=_payload(),
        result=result,
        job_id=JOB_ID,
    )

    assert identity.status == ANALYSIS_STATUS_SUCCEEDED
    assert result.summary.persisted_finding_count == 1
    with session_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
        findings = list(session.scalars(select(Finding)).all())
    assert len(runs) == 1
    assert runs[0].status == ANALYSIS_STATUS_SUCCEEDED
    assert len(findings) == 1
    assert findings[0].analysis_id == identity.id


def test_failed_result_persists_failed_run_without_findings(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    result = _result(
        outcome="failed",
        findings=[_finding("e" * 64)],
        error_message="static_analysis_unavailable",
    )

    identity = analysis_run_handler.persist_analysis_run_result(
        session_factory=session_factory,
        payload=_payload(),
        result=result,
        job_id=JOB_ID,
    )

    assert identity.status == ANALYSIS_STATUS_FAILED
    with session_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
        findings = list(session.scalars(select(Finding)).all())
    assert len(runs) == 1
    assert runs[0].status == ANALYSIS_STATUS_FAILED
    assert runs[0].error_message == "static_analysis_unavailable"
    assert findings == []


def test_finding_failure_rolls_back_run_and_findings(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    generated_ids = iter(
        [
            EXISTING_RUN_ID,
            "77777777-7777-4777-8777-777777777777",
            "77777777-7777-4777-8777-777777777777",
        ]
    )
    monkeypatch.setattr(
        analysis_persistence_service, "uuid4", lambda: next(generated_ids)
    )
    result = _result(
        outcome="complete", findings=[_finding("a" * 64), _finding("b" * 64)]
    )

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.persist_analysis_run_result(
            session_factory=session_factory,
            payload=_payload(),
            result=result,
            job_id=JOB_ID,
        )

    _assert_safe_failure(exc_info)
    with session_factory() as session:
        assert list(session.scalars(select(AnalysisRun)).all()) == []
        assert list(session.scalars(select(Finding)).all()) == []


def test_replay_of_same_job_returns_existing_run(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    first = analysis_run_handler.persist_analysis_run_result(
        session_factory=session_factory,
        payload=_payload(),
        result=_result(),
        job_id=JOB_ID,
    )
    second_result = _result()
    second = analysis_run_handler.persist_analysis_run_result(
        session_factory=session_factory,
        payload=_payload(),
        result=second_result,
        job_id=JOB_ID,
    )

    assert second == first
    assert second.id == first.id
    assert second_result.summary.persisted_finding_count == 0
    with session_factory() as session:
        assert len(list(session.scalars(select(AnalysisRun)).all())) == 1


def test_replay_does_not_duplicate_findings(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    first = analysis_run_handler.persist_analysis_run_result(
        session_factory=session_factory,
        payload=_payload(),
        result=_result(),
        job_id=JOB_ID,
    )
    with session_factory() as session:
        before = sorted(
            (finding.id, finding.analysis_id, finding.fingerprint)
            for finding in session.scalars(select(Finding)).all()
        )

    replay = analysis_run_handler.persist_analysis_run_result(
        session_factory=session_factory,
        payload=_payload(),
        result=_result(),
        job_id=JOB_ID,
    )

    assert replay.id == first.id
    with session_factory() as session:
        after = sorted(
            (finding.id, finding.analysis_id, finding.fingerprint)
            for finding in session.scalars(select(Finding)).all()
        )
    assert after == before
    assert len(after) == 2


def test_different_job_ids_persist_same_repository_commit_independently(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    first = analysis_run_handler.persist_analysis_run_result(
        session_factory=session_factory,
        payload=_payload(),
        result=_result(),
        job_id=JOB_ID,
    )
    second = analysis_run_handler.persist_analysis_run_result(
        session_factory=session_factory,
        payload=_payload(),
        result=_result(),
        job_id=OTHER_JOB_ID,
    )

    assert first.id != second.id
    with session_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
        findings = list(session.scalars(select(Finding)).all())
    assert {run.job_id for run in runs} == {JOB_ID, OTHER_JOB_ID}
    assert all(
        run.repository_id == REPO_ID and run.commit_sha == COMMIT_SHA for run in runs
    )
    assert len(findings) == 4


def test_unique_conflict_recovery_uses_existing_session(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    created: list[Session] = []

    def _tracking_factory() -> Session:
        session = session_factory()
        created.append(session)
        return session

    first = analysis_run_handler.persist_analysis_run_result(
        session_factory=_tracking_factory,
        payload=_payload(),
        result=_result(),
        job_id=JOB_ID,
    )
    assert len(created) == 1
    write_session = created[0]

    _miss_first_job_lookup(monkeypatch)
    replay = analysis_run_handler.persist_analysis_run_result(
        session_factory=_tracking_factory,
        payload=_payload(),
        result=_result(),
        job_id=JOB_ID,
    )

    assert replay == first
    # Only the caller's session is opened; conflict recovery must not open a
    # second overlapping session.
    assert len(created) == 2
    conflict_session = created[1]
    assert conflict_session is not write_session
    assert not conflict_session.in_transaction()


def test_matching_job_repository_and_commit_permits_replay(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    _insert_run(session_factory)
    with session_factory() as session, session.begin():
        session.add(
            Finding(
                id="88888888-8888-4888-8888-888888888888",
                analysis_id=EXISTING_RUN_ID,
                repository_id=REPO_ID,
                rule_id="S105",
                fingerprint="a" * 64,
                title="S105",
                description="existing finding",
                severity="medium",
                category="security",
                file_path="pkg/a.py",
                line_number=1,
                status=FINDING_STATUS_OPEN,
            )
        )

    identity = analysis_run_handler.persist_analysis_run_result(
        session_factory=session_factory,
        payload=_payload(),
        result=_result(),
        job_id=JOB_ID,
    )

    assert identity.id == EXISTING_RUN_ID
    assert identity.job_id == JOB_ID
    assert identity.repository_id == REPO_ID
    assert identity.commit_sha == COMMIT_SHA
    with session_factory() as session:
        assert len(list(session.scalars(select(AnalysisRun)).all())) == 1
        assert len(list(session.scalars(select(Finding)).all())) == 1


def test_repository_mismatch_rejects_replay_safely(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    _insert_run(session_factory, repository_id=OTHER_REPO_ID)

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.persist_analysis_run_result(
            session_factory=session_factory,
            payload=_payload(),
            result=_result(),
            job_id=JOB_ID,
        )

    _assert_safe_failure(exc_info)
    with session_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
        assert len(runs) == 1
        assert runs[0].repository_id == OTHER_REPO_ID
        assert list(session.scalars(select(Finding)).all()) == []


def test_commit_sha_mismatch_rejects_replay_safely(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    _insert_run(session_factory, commit_sha=OTHER_COMMIT_SHA)

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.persist_analysis_run_result(
            session_factory=session_factory,
            payload=_payload(),
            result=_result(),
            job_id=JOB_ID,
        )

    _assert_safe_failure(exc_info)
    with session_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
        assert len(runs) == 1
        assert runs[0].commit_sha == OTHER_COMMIT_SHA
        assert list(session.scalars(select(Finding)).all()) == []


def test_job_id_mismatch_rejects_replay_safely(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    _insert_run(session_factory, job_id=OTHER_JOB_ID)
    _force_lookup_job_id(
        monkeypatch, existing_run_id=EXISTING_RUN_ID, lookup_job_id=OTHER_JOB_ID
    )

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.persist_analysis_run_result(
            session_factory=session_factory,
            payload=_payload(),
            result=_result(),
            job_id=JOB_ID,
        )

    _assert_safe_failure(exc_info)
    with session_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
        assert len(runs) == 1
        assert runs[0].job_id == OTHER_JOB_ID
        assert list(session.scalars(select(Finding)).all()) == []


def test_missing_existing_row_after_uniqueness_conflict_fails_safely(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    _insert_run(session_factory, job_id=OTHER_JOB_ID)
    monkeypatch.setattr(analysis_persistence_service, "uuid4", lambda: EXISTING_RUN_ID)

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.persist_analysis_run_result(
            session_factory=session_factory,
            payload=_payload(),
            result=_result(),
            job_id=JOB_ID,
        )

    _assert_safe_failure(exc_info)
    with session_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
        assert len(runs) == 1
        assert runs[0].job_id == OTHER_JOB_ID
        assert list(session.scalars(select(Finding)).all()) == []


def test_existing_row_lookup_failure_fails_safely(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    _insert_run(session_factory, job_id=OTHER_JOB_ID)
    monkeypatch.setattr(analysis_persistence_service, "uuid4", lambda: EXISTING_RUN_ID)
    original_scalars = Session.scalars

    def _failing_scalars(self: Session, statement: Any, *args: Any, **kwargs: Any):
        if "analysis_runs" in str(statement).lower():
            raise RuntimeError(f"lookup unavailable: {SECRET_DETAIL}")
        return original_scalars(self, statement, *args, **kwargs)

    monkeypatch.setattr(Session, "scalars", _failing_scalars)

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.persist_analysis_run_result(
            session_factory=session_factory,
            payload=_payload(),
            result=_result(),
            job_id=JOB_ID,
        )

    _assert_safe_failure(exc_info)
    monkeypatch.undo()  # restore Session.scalars before the verification query
    with session_factory() as session:
        assert len(list(session.scalars(select(AnalysisRun)).all())) == 1


def test_legacy_null_job_id_rows_remain_supported(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    _insert_run(session_factory, run_id=EXISTING_RUN_ID, job_id=None)
    _insert_run(
        session_factory,
        run_id="99999999-9999-4999-8999-999999999999",
        job_id=None,
    )

    with session_factory() as session, session.begin():
        AnalysisPersistenceService(session).persist_terminal_result(
            _result(outcome="failed"), job_id=None
        )

    with session_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
    assert len(runs) == 3
    assert all(run.job_id is None for run in runs)


def test_persistence_failure_does_not_leak_internal_exception_details(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    monkeypatch.setattr(
        AnalysisPersistenceService,
        "_write_terminal",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            RuntimeError(f"database failure with {SECRET_DETAIL} on analysis_runs")
        ),
    )

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.persist_analysis_run_result(
            session_factory=session_factory,
            payload=_payload(),
            result=_result(),
            job_id=JOB_ID,
        )

    _assert_safe_failure(exc_info)
    with session_factory() as session:
        assert list(session.scalars(select(AnalysisRun)).all()) == []
        assert list(session.scalars(select(Finding)).all()) == []


@pytest.mark.parametrize("bad_job_id", [None, "", "X" * 37, 12345])
def test_invalid_job_id_fails_without_opening_a_session(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    bad_job_id: Any,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    monkeypatch.setattr(
        analysis_run_handler,
        "AnalysisPersistenceService",
        lambda *_args, **_kwargs: pytest.fail(
            "no persistence service should be created"
        ),
    )

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.persist_analysis_run_result(
            session_factory=session_factory,
            payload=_payload(),
            result=_result(),
            job_id=bad_job_id,
        )

    _assert_safe_failure(exc_info)


def test_m8_consistency_still_guards_m9_persistence(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    monkeypatch.setattr(
        analysis_run_handler,
        "AnalysisPersistenceService",
        lambda *_args, **_kwargs: pytest.fail("no persistence on M8 rejection"),
    )

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.persist_analysis_run_result(
            session_factory=session_factory,
            payload=_payload(),
            result=_result(commit_sha=OTHER_COMMIT_SHA),
            job_id=JOB_ID,
        )

    assert exc_info.value.code == analysis_run_handler.ANALYSIS_INPUT_INVALID_CODE
    assert exc_info.value.message == analysis_run_handler.ANALYSIS_INPUT_INVALID_MESSAGE
    assert exc_info.value.__cause__ is None


def test_m1_to_m8_constants_and_boundaries_remain_unchanged() -> None:
    assert (
        analysis_run_handler.ANALYSIS_INVALID_PAYLOAD_CODE == "analysis_invalid_payload"
    )
    assert (
        analysis_run_handler.ANALYSIS_SNAPSHOT_MISSING_CODE
        == "analysis_snapshot_missing"
    )
    assert (
        analysis_run_handler.ANALYSIS_SNAPSHOT_INVALID_CODE
        == "analysis_snapshot_invalid"
    )
    assert analysis_run_handler.ANALYSIS_INPUT_INVALID_CODE == "analysis_input_invalid"
    assert (
        analysis_run_handler.ANALYSIS_PERSISTENCE_FAILED_CODE
        == "analysis_persistence_failed"
    )
    assert (
        analysis_run_handler.analysis_persistence_error().message
        == AnalysisPersistenceError.message
    )
    assert analysis_run_handler.analysis_persistence_error().code == (
        AnalysisPersistenceError.code
    )


# --- Correction 1: exact IntegrityError classification and session closure ---

DUPLICATE_FINDING_ID = "88888888-8888-4888-8888-888888888888"
NEW_RUN_ID = "77777777-7777-4777-8777-777777777777"


def _steer_recovery_lookup(
    monkeypatch: pytest.MonkeyPatch, *, lookup_job_id: str
) -> None:
    """Point any recovered-session run lookup at a chosen job_id."""

    original_select = analysis_persistence_service.select

    def _select(entity: Any, *args: Any, **kwargs: Any):
        if entity is AnalysisRun and not args and not kwargs:
            return original_select(AnalysisRun).where(
                AnalysisRun.job_id == lookup_job_id
            )
        return original_select(entity, *args, **kwargs)

    monkeypatch.setattr(analysis_persistence_service, "select", _select)


def _insert_finding(
    session_factory: sessionmaker[Session],
    *,
    finding_id: str = DUPLICATE_FINDING_ID,
    analysis_id: str = EXISTING_RUN_ID,
) -> None:
    with session_factory() as session, session.begin():
        session.add(
            Finding(
                id=finding_id,
                analysis_id=analysis_id,
                repository_id=REPO_ID,
                rule_id="S105",
                fingerprint="f" * 64,
                title="S105",
                description="existing finding",
                severity="medium",
                category="security",
                file_path="pkg/a.py",
                line_number=1,
                status=FINDING_STATUS_OPEN,
            )
        )


def _fk_enforced_session_factory() -> sessionmaker[Session]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _enable_foreign_keys(dbapi_connection, _connection_record):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine, tables=[AnalysisRun.__table__, Finding.__table__])
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE repositories (id TEXT PRIMARY KEY)"))
    return sessionmaker(bind=engine, expire_on_commit=False)


def test_sqlite_classifier_matches_only_exact_job_id_unique_violation(
    session_factory: sessionmaker[Session],
) -> None:
    """Real SQLite constraint errors are classified by exact table/column evidence."""

    with session_factory() as session, session.begin():
        session.execute(
            text(
                "INSERT INTO analysis_runs "
                "(id, job_id, repository_id, commit_sha, status, trigger_type) "
                "VALUES (:id, :job, :repo, :sha, 'succeeded', 'manual')"
            ),
            {"id": EXISTING_RUN_ID, "job": JOB_ID, "repo": REPO_ID, "sha": COMMIT_SHA},
        )
        session.execute(
            text(
                "INSERT INTO findings "
                "(id, analysis_id, repository_id, rule_id, fingerprint, title, "
                "description, severity, category, file_path, status) "
                "VALUES (:id, :run, :repo, 'S105', 'a', 't', 'd', "
                "'medium', 'security', 'p', 'open')"
            ),
            {"id": DUPLICATE_FINDING_ID, "run": EXISTING_RUN_ID, "repo": REPO_ID},
        )

    insert_run = (
        "INSERT INTO analysis_runs "
        "(id, job_id, repository_id, commit_sha, status, trigger_type) "
        "VALUES (:id, :job, :repo, :sha, 'succeeded', 'manual')"
    )
    insert_finding = (
        "INSERT INTO findings "
        "(id, analysis_id, repository_id, rule_id, fingerprint, title, "
        "description, severity, category, file_path, status) "
        "VALUES (:id, :run, :repo, 'S105', 'b', 't', 'd', "
        "'medium', 'security', 'p', 'open')"
    )
    statements = (
        (
            insert_run,
            {"id": NEW_RUN_ID, "job": JOB_ID, "repo": REPO_ID, "sha": COMMIT_SHA},
            True,
        ),
        (
            insert_run,
            {
                "id": EXISTING_RUN_ID,
                "job": OTHER_JOB_ID,
                "repo": REPO_ID,
                "sha": COMMIT_SHA,
            },
            False,
        ),
        (
            insert_finding,
            {"id": DUPLICATE_FINDING_ID, "run": EXISTING_RUN_ID, "repo": REPO_ID},
            False,
        ),
        (
            insert_run,
            {"id": NEW_RUN_ID, "job": OTHER_JOB_ID, "repo": None, "sha": COMMIT_SHA},
            False,
        ),
    )
    with session_factory() as session:
        for statement, params, expected in statements:
            with pytest.raises(IntegrityError) as exc_info, session.begin():
                session.execute(text(statement), params)
            assert _is_job_id_unique_conflict(exc_info.value, session) is expected


@pytest.mark.parametrize(
    ("dialect", "driver_error", "expected"),
    [
        (
            "mysql",
            PyMySQLIntegrityError(
                1062, "Duplicate entry 'j' for key 'uq_analysis_runs_job_id'"
            ),
            True,
        ),
        (
            "mysql",
            PyMySQLIntegrityError(
                1062,
                "Duplicate entry 'j' for key 'analysis_runs.uq_analysis_runs_job_id'",
            ),
            True,
        ),
        (
            "mysql",
            PyMySQLIntegrityError(
                1062, "Duplicate entry 'j' for key uq_analysis_runs_job_id"
            ),
            True,
        ),
        (
            "mysql",
            PyMySQLIntegrityError(1062, "Duplicate entry 'r' for key 'PRIMARY'"),
            False,
        ),
        (
            "mysql",
            PyMySQLIntegrityError(
                1062, "Duplicate entry 'j' for key 'uq_analysis_runs_job_id_other'"
            ),
            False,
        ),
        (
            "mysql",
            PyMySQLIntegrityError(
                1452,
                "Cannot add or update a child row for key 'uq_analysis_runs_job_id'",
            ),
            False,
        ),
        (
            "mysql",
            PyMySQLIntegrityError(
                9999, "unknown failure for key 'uq_analysis_runs_job_id'"
            ),
            False,
        ),
        (
            "mysql",
            RuntimeError(
                "Duplicate entry 'j' for key 'analysis_runs.uq_analysis_runs_job_id'"
            ),
            False,
        ),
        (
            "mariadb",
            PyMySQLIntegrityError(
                1062,
                "Duplicate entry 'j' for key 'analysis_runs.uq_analysis_runs_job_id'",
            ),
            True,
        ),
        (
            "postgresql",
            PyMySQLIntegrityError(
                1062,
                "Duplicate entry 'j' for key 'analysis_runs.uq_analysis_runs_job_id'",
            ),
            False,
        ),
        (
            "sqlite",
            PyMySQLIntegrityError(
                1062,
                "Duplicate entry 'j' for key 'analysis_runs.uq_analysis_runs_job_id'",
            ),
            False,
        ),
    ],
)
def test_mysql_classifier_is_strict_about_errno_and_named_key(
    dialect: str, driver_error: Exception, expected: bool
) -> None:
    db = MagicMock()
    db.get_bind.return_value.dialect.name = dialect
    wrapped = IntegrityError("INSERT INTO analysis_runs ...", {}, driver_error)
    assert _is_job_id_unique_conflict(wrapped, db) is expected


def test_actual_job_id_conflict_uses_savepoint_and_preserves_caller_session(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    _insert_run(session_factory)
    events: list[str] = []
    created: list[Session] = []

    def _tracking_factory() -> Session:
        events.append("open")
        session = session_factory()
        created.append(session)
        return session

    _miss_first_job_lookup(monkeypatch)
    original_close = Session.close

    def _recording_close(self: Session) -> None:
        if self is created[0]:
            events.append("close")
        return original_close(self)

    monkeypatch.setattr(Session, "close", _recording_close)

    identity = analysis_run_handler.persist_analysis_run_result(
        session_factory=_tracking_factory,
        payload=_payload(),
        result=_result(),
        job_id=JOB_ID,
    )

    assert identity.id == EXISTING_RUN_ID
    assert identity.job_id == JOB_ID
    assert identity.repository_id == REPO_ID
    assert identity.commit_sha == COMMIT_SHA
    # Only the caller/context-manager close of the original session occurs.
    # The conflicting insert is isolated by SAVEPOINT; service must not close/rollback it.
    assert events == ["open", "close"]
    assert len(created) == 1
    caller_session = created[0]
    assert not caller_session.in_transaction()


def test_duplicate_analysis_run_id_does_not_trigger_replay(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    _insert_run(session_factory, run_id=EXISTING_RUN_ID, job_id=OTHER_JOB_ID)
    monkeypatch.setattr(analysis_persistence_service, "uuid4", lambda: EXISTING_RUN_ID)
    created: list[Session] = []

    def _tracking_factory() -> Session:
        session = session_factory()
        created.append(session)
        return session

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.persist_analysis_run_result(
            session_factory=_tracking_factory,
            payload=_payload(),
            result=_result(),
            job_id=JOB_ID,
        )

    _assert_safe_failure(exc_info)
    assert len(created) == 1
    with session_factory() as session:
        assert len(list(session.scalars(select(AnalysisRun)).all())) == 1
        assert list(session.scalars(select(Finding)).all()) == []


def test_duplicate_finding_id_does_not_trigger_replay(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    _insert_run(session_factory, job_id=OTHER_JOB_ID)
    _insert_finding(session_factory)
    _steer_recovery_lookup(monkeypatch, lookup_job_id=OTHER_JOB_ID)
    generated_ids = iter([NEW_RUN_ID, DUPLICATE_FINDING_ID])
    monkeypatch.setattr(
        analysis_persistence_service, "uuid4", lambda: next(generated_ids)
    )
    created: list[Session] = []

    def _tracking_factory() -> Session:
        session = session_factory()
        created.append(session)
        return session

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.persist_analysis_run_result(
            session_factory=_tracking_factory,
            payload=_payload(),
            result=_result(),
            job_id=JOB_ID,
        )

    _assert_safe_failure(exc_info)
    assert len(created) == 1
    assert not created[0].in_transaction()
    with session_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
        findings = list(session.scalars(select(Finding)).all())
    assert len(runs) == 1
    assert runs[0].id == EXISTING_RUN_ID
    assert len(findings) == 1
    assert findings[0].id == DUPLICATE_FINDING_ID


def test_foreign_key_integrity_failure_does_not_trigger_replay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    factory = _fk_enforced_session_factory()
    created: list[Session] = []

    def _tracking_factory() -> Session:
        session = factory()
        created.append(session)
        return session

    try:
        with factory() as session:
            with pytest.raises(IntegrityError) as raw_exc, session.begin():
                session.execute(
                    text(
                        "INSERT INTO analysis_runs "
                        "(id, job_id, repository_id, commit_sha, status, trigger_type) "
                        "VALUES (:id, :job, :repo, :sha, 'succeeded', 'manual')"
                    ),
                    {
                        "id": EXISTING_RUN_ID,
                        "job": JOB_ID,
                        "repo": REPO_ID,
                        "sha": COMMIT_SHA,
                    },
                )
            assert "FOREIGN KEY constraint failed" in str(raw_exc.value.orig)
            assert _is_job_id_unique_conflict(raw_exc.value, session) is False

        with pytest.raises(TerminalJobError) as exc_info:
            analysis_run_handler.persist_analysis_run_result(
                session_factory=_tracking_factory,
                payload=_payload(),
                result=_result(),
                job_id=JOB_ID,
            )

        _assert_safe_failure(exc_info)
        assert len(created) == 1
        assert not created[0].in_transaction()
        with factory() as session:
            assert list(session.scalars(select(AnalysisRun)).all()) == []
            assert list(session.scalars(select(Finding)).all()) == []
    finally:
        factory.kw["bind"].dispose()


def test_unrecognized_integrity_error_never_triggers_replay(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    _insert_run(session_factory)
    _steer_recovery_lookup(monkeypatch, lookup_job_id=JOB_ID)
    created: list[Session] = []

    def _tracking_factory() -> Session:
        session = session_factory()
        created.append(session)
        return session

    def _unknown_integrity_error(*_args, **_kwargs):
        raise IntegrityError(
            "INSERT INTO analysis_runs ...",
            {},
            RuntimeError(f"unrecognized constraint {SECRET_DETAIL}"),
        )

    monkeypatch.setattr(
        AnalysisPersistenceService, "_write_terminal", _unknown_integrity_error
    )

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.persist_analysis_run_result(
            session_factory=_tracking_factory,
            payload=_payload(),
            result=_result(),
            job_id=JOB_ID,
        )

    _assert_safe_failure(exc_info)
    assert len(created) == 1


def test_replay_check_failure_preserves_safe_error_without_mutating_caller_session(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    _insert_run(session_factory)
    _miss_first_job_lookup(monkeypatch)

    def _boom_replay(self, job_id, result, *, expected_status):  # type: ignore[no-untyped-def]
        raise RuntimeError(f"replay leaked {SECRET_DETAIL}")

    monkeypatch.setattr(AnalysisPersistenceService, "_replay_existing_run", _boom_replay)

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.persist_analysis_run_result(
            session_factory=session_factory,
            payload=_payload(),
            result=_result(),
            job_id=JOB_ID,
        )

    _assert_safe_failure(exc_info)
    with session_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
        assert len(runs) == 1
        assert runs[0].id == EXISTING_RUN_ID
        assert list(session.scalars(select(Finding)).all()) == []


# --- Correction 2: replay outcome/status consistency ---


def _finding_state(session_factory: sessionmaker[Session]):
    with session_factory() as session:
        return sorted(
            (
                finding.id,
                finding.analysis_id,
                finding.fingerprint,
                finding.status,
            )
            for finding in session.scalars(select(Finding)).all()
        )


def test_replay_rejects_complete_result_against_existing_failed_run(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    first = analysis_run_handler.persist_analysis_run_result(
        session_factory=session_factory,
        payload=_payload(),
        result=_result(
            outcome="failed",
            findings=[],
            error_message="static_analysis_unavailable",
        ),
        job_id=JOB_ID,
    )
    assert first.status == ANALYSIS_STATUS_FAILED
    _insert_finding(session_factory, analysis_id=first.id)
    findings_before = _finding_state(session_factory)

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.persist_analysis_run_result(
            session_factory=session_factory,
            payload=_payload(),
            result=_result(outcome="complete"),
            job_id=JOB_ID,
        )

    _assert_safe_failure(exc_info)
    with session_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
    assert len(runs) == 1
    assert runs[0].id == first.id
    assert runs[0].status == ANALYSIS_STATUS_FAILED
    assert runs[0].error_message == "static_analysis_unavailable"
    assert _finding_state(session_factory) == findings_before


def test_replay_rejects_failed_result_against_existing_succeeded_run(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    first = analysis_run_handler.persist_analysis_run_result(
        session_factory=session_factory,
        payload=_payload(),
        result=_result(outcome="complete"),
        job_id=JOB_ID,
    )
    assert first.status == ANALYSIS_STATUS_SUCCEEDED
    findings_before = _finding_state(session_factory)
    assert len(findings_before) == 2

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.persist_analysis_run_result(
            session_factory=session_factory,
            payload=_payload(),
            result=_result(
                outcome="failed",
                findings=[],
                error_message="static_analysis_unavailable",
            ),
            job_id=JOB_ID,
        )

    _assert_safe_failure(exc_info)
    with session_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
    assert len(runs) == 1
    assert runs[0].id == first.id
    assert runs[0].status == ANALYSIS_STATUS_SUCCEEDED
    assert runs[0].error_message is None
    assert _finding_state(session_factory) == findings_before


@pytest.mark.parametrize("outcome", ["complete", "partial_static"])
def test_same_status_replay_succeeds_without_duplicating_findings(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    outcome: str,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    first = analysis_run_handler.persist_analysis_run_result(
        session_factory=session_factory,
        payload=_payload(),
        result=_result(outcome=outcome),
        job_id=JOB_ID,
    )
    findings_before = _finding_state(session_factory)

    replay = analysis_run_handler.persist_analysis_run_result(
        session_factory=session_factory,
        payload=_payload(),
        result=_result(outcome=outcome),
        job_id=JOB_ID,
    )

    assert replay == first
    assert replay.status == ANALYSIS_STATUS_SUCCEEDED
    with session_factory() as session:
        assert len(list(session.scalars(select(AnalysisRun)).all())) == 1
    assert _finding_state(session_factory) == findings_before


def test_matching_failed_replay_returns_original_identity_without_changes(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    first = analysis_run_handler.persist_analysis_run_result(
        session_factory=session_factory,
        payload=_payload(),
        result=_result(
            outcome="failed",
            findings=[],
            error_message="static_analysis_unavailable",
        ),
        job_id=JOB_ID,
    )
    assert first.status == ANALYSIS_STATUS_FAILED

    with session_factory() as session:
        original = session.get(AnalysisRun, first.id)
        assert original is not None
        original_times = (original.started_at, original.completed_at)
        original_created_at = original.created_at

    later = datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=1)
    replay_result = _result(
        outcome="failed",
        findings=[],
        error_message="different_safe_error",
    )
    replay_result.started_at = later
    replay_result.completed_at = later
    second = analysis_run_handler.persist_analysis_run_result(
        session_factory=session_factory,
        payload=_payload(),
        result=replay_result,
        job_id=JOB_ID,
    )

    assert second == first
    assert second.id == first.id
    assert second.status == ANALYSIS_STATUS_FAILED
    assert replay_result.summary.persisted_finding_count == 0
    with session_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
        findings = list(session.scalars(select(Finding)).all())
    assert len(runs) == 1
    assert (runs[0].started_at, runs[0].completed_at) == original_times
    assert runs[0].created_at == original_created_at
    assert runs[0].error_message == "static_analysis_unavailable"
    assert findings == []


def test_conflict_fallback_uses_caller_session_and_preserves_outer_transaction(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    _insert_run(session_factory)
    _insert_finding(session_factory)
    findings_before = _finding_state(session_factory)
    _miss_first_job_lookup(monkeypatch)
    monkeypatch.setattr(
        AnalysisPersistenceService,
        "_supports_for_update",
        staticmethod(lambda _session: True),
    )

    factory_calls: list[Session] = []

    def _tracking_factory() -> Session:
        session = session_factory()
        factory_calls.append(session)
        return session

    with session_factory() as caller:
        caller.begin()
        outer_tx = caller.get_transaction()
        assert outer_tx is not None

        real_scalar = caller.scalar
        real_commit = caller.commit
        real_rollback = caller.rollback
        real_close = caller.close
        scalar_statements: list[Any] = []
        lifecycle: list[str] = []

        def _spy_scalar(statement: Any, *args: Any, **kwargs: Any) -> Any:
            scalar_statements.append(statement)
            return real_scalar(statement, *args, **kwargs)

        def _spy_commit() -> None:
            lifecycle.append("commit")
            real_commit()

        def _spy_rollback() -> None:
            lifecycle.append("rollback")
            real_rollback()

        def _spy_close() -> None:
            lifecycle.append("close")
            real_close()

        monkeypatch.setattr(caller, "scalar", _spy_scalar)
        monkeypatch.setattr(caller, "commit", _spy_commit)
        monkeypatch.setattr(caller, "rollback", _spy_rollback)
        monkeypatch.setattr(caller, "close", _spy_close)

        identity = AnalysisPersistenceService(
            caller, session_factory=_tracking_factory
        ).persist_terminal_result(_result(), job_id=JOB_ID)

        assert identity.id == EXISTING_RUN_ID
        assert identity.job_id == JOB_ID
        assert identity.repository_id == REPO_ID
        assert identity.commit_sha == COMMIT_SHA
        assert identity.status == ANALYSIS_STATUS_SUCCEEDED
        # Replay ran on caller itself: no second session, no commit/rollback/close.
        assert factory_calls == []
        assert lifecycle == []
        assert caller.in_transaction()
        assert caller.get_transaction() is outer_tx

        # The fallback lookup is a populate_existing locking read on self.db.
        assert len(scalar_statements) == 1
        statement = scalar_statements[0]
        assert statement.get_execution_options().get("populate_existing") is True
        assert "FOR UPDATE" in str(statement.compile(dialect=mysql.dialect()))

        assert len(list(caller.scalars(select(AnalysisRun)).all())) == 1
        caller.commit()
        assert not caller.in_transaction()
        assert lifecycle == ["commit"]

    with session_factory() as check:
        assert len(list(check.scalars(select(AnalysisRun)).all())) == 1
    assert _finding_state(session_factory) == findings_before


@pytest.mark.parametrize(
    ("case", "winner_status", "winner_repo_id", "winner_commit_sha"),
    [
        ("missing", ANALYSIS_STATUS_SUCCEEDED, REPO_ID, COMMIT_SHA),
        ("queued", "queued", REPO_ID, COMMIT_SHA),
        ("repository", ANALYSIS_STATUS_SUCCEEDED, OTHER_REPO_ID, COMMIT_SHA),
        ("commit", ANALYSIS_STATUS_SUCCEEDED, REPO_ID, OTHER_COMMIT_SHA),
        ("status", ANALYSIS_STATUS_FAILED, REPO_ID, COMMIT_SHA),
    ],
)
def test_conflict_fallback_rejects_unusable_winners_on_caller_session(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    winner_status: str,
    winner_repo_id: str,
    winner_commit_sha: str,
) -> None:
    _forbid_non_persistence_work(monkeypatch)
    _insert_run(
        session_factory,
        repository_id=winner_repo_id,
        commit_sha=winner_commit_sha,
        status=winner_status,
    )

    if case == "missing":
        real_load = AnalysisPersistenceService._load_existing_run_for_job

        def _always_miss(
            self: AnalysisPersistenceService, jid: str, *, for_update: bool
        ) -> AnalysisRun | None:
            if jid == JOB_ID:
                return None
            return real_load(self, jid, for_update=for_update)

        monkeypatch.setattr(
            AnalysisPersistenceService, "_load_existing_run_for_job", _always_miss
        )
    else:
        _miss_first_job_lookup(monkeypatch)

    factory_calls: list[Session] = []

    def _tracking_factory() -> Session:
        session = session_factory()
        factory_calls.append(session)
        return session

    with session_factory() as caller:
        caller.begin()
        outer_tx = caller.get_transaction()
        real_close = caller.close
        close_calls: list[str] = []

        def _spy_close() -> None:
            close_calls.append("close")
            real_close()

        monkeypatch.setattr(caller, "close", _spy_close)

        with pytest.raises(AnalysisPersistenceError):
            AnalysisPersistenceService(
                caller, session_factory=_tracking_factory
            ).persist_terminal_result(_result(), job_id=JOB_ID)

        assert factory_calls == []
        assert close_calls == []
        assert caller.in_transaction()
        assert caller.get_transaction() is outer_tx
        assert caller.execute(text("SELECT 1")).scalar_one() == 1
        caller.rollback()
        assert not caller.in_transaction()

    with session_factory() as check:
        runs = list(check.scalars(select(AnalysisRun)).all())
        findings = list(check.scalars(select(Finding)).all())
    assert len(runs) == 1
    assert runs[0].id == EXISTING_RUN_ID
    assert runs[0].status == winner_status
    assert runs[0].repository_id == winner_repo_id
    assert runs[0].commit_sha == winner_commit_sha
    assert findings == []
