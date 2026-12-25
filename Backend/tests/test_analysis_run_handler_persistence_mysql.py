"""Opt-in real-MySQL tests for M9 analysis persistence and idempotency.

Run with ``CODEVANTA_TEST_MYSQL_URL`` pointing at an isolated loopback scratch
database whose name starts with one of the approved scratch prefixes in
``tests.mysql_test_support``. Those helpers refuse project databases and remote
hosts. No SQLite substitute is used for MySQL DDL/constraint evidence.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.models.analysis_run import AnalysisRun
from app.models.finding import Finding
from app.schemas.analysis import (
    AnalysisSummary,
    RepositoryAnalysisResult,
    ValidatedFinding,
)
from app.schemas.job import AnalysisRunPayload
from app.services import analysis_persistence_service
from app.services.analysis_persistence_service import (
    ANALYSIS_STATUS_FAILED,
    ANALYSIS_STATUS_SUCCEEDED,
    FINDING_STATUS_OPEN,
    _is_job_id_unique_conflict,
)
from app.worker import analysis_run_handler
from app.worker.errors import TerminalJobError
from tests.mysql_test_support import (
    assert_alembic_ok,
    create_scratch_engine,
    mysql_scratch_url,
    reset_scratch_database,
    run_alembic,
)

REPOSITORY_ID = "11111111-1111-4111-8111-111111111111"
USER_ID = "33333333-3333-4333-8333-333333333333"
COMMIT_SHA = "a" * 40
OTHER_COMMIT_SHA = "b" * 40
JOB_ID = "44444444-4444-4444-8444-444444444444"
OTHER_JOB_ID = "55555555-5555-4555-8555-555555555555"
INSTALLATION_ID = "77777777-7777-4777-8777-777777777777"


@pytest.fixture()
def mysql_analysis_factory():
    url = mysql_scratch_url()
    engine = create_scratch_engine(url)
    reset_scratch_database(engine)
    assert_alembic_ok(run_alembic(url, "upgrade", "head"))
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO github_installations "
                "(id, installation_id, account_login, account_type) "
                "VALUES (:id, 99, 'org', 'Organization')"
            ),
            {"id": INSTALLATION_ID},
        )
        connection.execute(
            text(
                "INSERT INTO repositories "
                "(id, installation_id, github_repo_id, name, full_name, repo_url, is_active) "
                "VALUES (:id, :installation_id, 42, 'repo', 'org/repo', "
                "'https://github.com/org/repo', 1)"
            ),
            {"id": REPOSITORY_ID, "installation_id": INSTALLATION_ID},
        )
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    yield factory
    engine.dispose()


def _payload() -> AnalysisRunPayload:
    return AnalysisRunPayload.model_validate(
        {"repository_id": REPOSITORY_ID, "user_id": USER_ID, "commit_sha": COMMIT_SHA}
    )


def _finding(fingerprint: str) -> ValidatedFinding:
    return ValidatedFinding(
        repository_id=REPOSITORY_ID,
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
    commit_sha: str = COMMIT_SHA,
    findings: list[ValidatedFinding] | None = None,
) -> RepositoryAnalysisResult:
    now = datetime.now(UTC).replace(tzinfo=None)
    selected = (
        findings if findings is not None else [_finding("a" * 64), _finding("b" * 64)]
    )
    return RepositoryAnalysisResult(
        repository_id=REPOSITORY_ID,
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
        error_message="static_analysis_unavailable" if outcome == "failed" else None,
        started_at=now,
        completed_at=now,
    )


def test_mysql_analysis_runs_job_id_schema_and_binary_collation(
    mysql_analysis_factory: sessionmaker[Session],
) -> None:
    with mysql_analysis_factory() as session:
        columns = {
            row[0]: row[1]
            for row in session.execute(
                text(
                    "SELECT COLUMN_NAME, COLLATION_NAME "
                    "FROM information_schema.COLUMNS "
                    "WHERE TABLE_SCHEMA = DATABASE() "
                    "AND TABLE_NAME = 'analysis_runs' AND COLUMN_NAME = 'job_id'"
                )
            )
        }
        assert columns == {"job_id": "utf8mb4_bin"}
        constraints = (
            session.execute(
                text(
                    "SELECT CONSTRAINT_NAME FROM information_schema.TABLE_CONSTRAINTS "
                    "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'analysis_runs' "
                    "AND CONSTRAINT_TYPE = 'UNIQUE' AND CONSTRAINT_NAME = 'uq_analysis_runs_job_id'"
                )
            )
            .scalars()
            .all()
        )
        assert constraints == ["uq_analysis_runs_job_id"]


def test_mysql_first_persist_and_same_job_replay(
    mysql_analysis_factory: sessionmaker[Session],
) -> None:
    first = analysis_run_handler.persist_analysis_run_result(
        session_factory=mysql_analysis_factory,
        payload=_payload(),
        result=_result(),
        job_id=JOB_ID,
    )
    replay = analysis_run_handler.persist_analysis_run_result(
        session_factory=mysql_analysis_factory,
        payload=_payload(),
        result=_result(),
        job_id=JOB_ID,
    )

    assert replay == first
    with mysql_analysis_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
        findings = list(session.scalars(select(Finding)).all())
    assert len(runs) == 1
    assert runs[0].id == first.id
    assert runs[0].job_id == JOB_ID
    assert runs[0].status == ANALYSIS_STATUS_SUCCEEDED
    assert len(findings) == 2
    assert all(finding.analysis_id == first.id for finding in findings)


def test_mysql_failed_outcome_and_distinct_jobs_same_commit(
    mysql_analysis_factory: sessionmaker[Session],
) -> None:
    succeeded = analysis_run_handler.persist_analysis_run_result(
        session_factory=mysql_analysis_factory,
        payload=_payload(),
        result=_result(outcome="partial_static"),
        job_id=JOB_ID,
    )
    failed = analysis_run_handler.persist_analysis_run_result(
        session_factory=mysql_analysis_factory,
        payload=_payload(),
        result=_result(outcome="failed", findings=[]),
        job_id=OTHER_JOB_ID,
    )

    assert succeeded.id != failed.id
    assert succeeded.status == ANALYSIS_STATUS_SUCCEEDED
    assert failed.status == ANALYSIS_STATUS_FAILED
    with mysql_analysis_factory() as session:
        runs = {run.job_id: run for run in session.scalars(select(AnalysisRun)).all()}
        findings = list(session.scalars(select(Finding)).all())
    assert set(runs) == {JOB_ID, OTHER_JOB_ID}
    assert runs[OTHER_JOB_ID].error_message == "static_analysis_unavailable"
    assert len(findings) == 2
    assert all(finding.analysis_id == succeeded.id for finding in findings)
    assert all(finding.status == FINDING_STATUS_OPEN for finding in findings)


def test_mysql_mismatched_existing_identity_rejects_replay_safely(
    mysql_analysis_factory: sessionmaker[Session],
) -> None:
    with mysql_analysis_factory() as session, session.begin():
        session.add(
            AnalysisRun(
                id="66666666-6666-4666-8666-666666666666",
                job_id=JOB_ID,
                repository_id=REPOSITORY_ID,
                commit_sha=OTHER_COMMIT_SHA,
                status=ANALYSIS_STATUS_SUCCEEDED,
                trigger_type="manual",
                started_at=datetime.now(UTC).replace(tzinfo=None),
                completed_at=datetime.now(UTC).replace(tzinfo=None),
                error_message=None,
            )
        )

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.persist_analysis_run_result(
            session_factory=mysql_analysis_factory,
            payload=_payload(),
            result=_result(),
            job_id=JOB_ID,
        )

    assert exc_info.value.code == "analysis_persistence_failed"
    assert exc_info.value.message == "Analysis results could not be persisted."
    assert exc_info.value.__cause__ is None
    with mysql_analysis_factory() as session:
        assert len(list(session.scalars(select(AnalysisRun)).all())) == 1
        assert list(session.scalars(select(Finding)).all()) == []


def test_mysql_legacy_null_job_id_rows_remain_supported(
    mysql_analysis_factory: sessionmaker[Session],
) -> None:
    with mysql_analysis_factory() as session, session.begin():
        for run_id in (
            "66666666-6666-4666-8666-666666666666",
            "88888888-8888-4888-8888-888888888888",
        ):
            session.add(
                AnalysisRun(
                    id=run_id,
                    job_id=None,
                    repository_id=REPOSITORY_ID,
                    commit_sha=COMMIT_SHA,
                    status=ANALYSIS_STATUS_SUCCEEDED,
                    trigger_type="manual",
                    started_at=datetime.now(UTC).replace(tzinfo=None),
                    completed_at=datetime.now(UTC).replace(tzinfo=None),
                    error_message=None,
                )
            )

    identity = analysis_run_handler.persist_analysis_run_result(
        session_factory=mysql_analysis_factory,
        payload=_payload(),
        result=_result(outcome="failed", findings=[]),
        job_id=JOB_ID,
    )

    assert identity.job_id == JOB_ID
    with mysql_analysis_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
    assert len(runs) == 3
    assert sum(run.job_id is None for run in runs) == 2


_EXISTING_RUN_ID = "66666666-6666-4666-8666-666666666666"
_NEW_RUN_ID = "77777777-7777-4777-8777-777777777777"
_EXISTING_FINDING_ID = "88888888-8888-4888-8888-888888888888"


def test_mysql_real_constraint_errors_classify_only_named_job_id_key(
    mysql_analysis_factory: sessionmaker[Session],
) -> None:
    first = analysis_run_handler.persist_analysis_run_result(
        session_factory=mysql_analysis_factory,
        payload=_payload(),
        result=_result(),
        job_id=JOB_ID,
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
        "VALUES (:id, :run, :repo, 'S105', :fp, 't', 'd', "
        "'medium', 'security', 'p', 'open')"
    )
    with mysql_analysis_factory() as session:
        with pytest.raises(IntegrityError) as job_conflict, session.begin():
            session.execute(
                text(insert_run),
                {
                    "id": _NEW_RUN_ID,
                    "job": JOB_ID,
                    "repo": REPOSITORY_ID,
                    "sha": COMMIT_SHA,
                },
            )
        assert job_conflict.value.orig.args[0] == 1062
        assert "uq_analysis_runs_job_id" in job_conflict.value.orig.args[1]
        assert _is_job_id_unique_conflict(job_conflict.value, session) is True

        with pytest.raises(IntegrityError) as pk_conflict, session.begin():
            session.execute(
                text(insert_run),
                {
                    "id": first.id,
                    "job": OTHER_JOB_ID,
                    "repo": REPOSITORY_ID,
                    "sha": COMMIT_SHA,
                },
            )
        assert _is_job_id_unique_conflict(pk_conflict.value, session) is False

        with pytest.raises(IntegrityError) as fk_failure, session.begin():
            session.execute(
                text(insert_run),
                {
                    "id": _NEW_RUN_ID,
                    "job": OTHER_JOB_ID,
                    "repo": "99999999-9999-4999-8999-999999999999",
                    "sha": COMMIT_SHA,
                },
            )
        assert _is_job_id_unique_conflict(fk_failure.value, session) is False

        with session.begin():
            session.execute(
                text(insert_finding),
                {
                    "id": _EXISTING_FINDING_ID,
                    "run": first.id,
                    "repo": REPOSITORY_ID,
                    "fp": "a",
                },
            )
        with pytest.raises(IntegrityError) as finding_pk_conflict, session.begin():
            session.execute(
                text(insert_finding),
                {
                    "id": _EXISTING_FINDING_ID,
                    "run": first.id,
                    "repo": REPOSITORY_ID,
                    "fp": "b",
                },
            )
        assert _is_job_id_unique_conflict(finding_pk_conflict.value, session) is False

    replay = analysis_run_handler.persist_analysis_run_result(
        session_factory=mysql_analysis_factory,
        payload=_payload(),
        result=_result(),
        job_id=JOB_ID,
    )
    assert replay == first
    with mysql_analysis_factory() as session:
        assert len(list(session.scalars(select(AnalysisRun)).all())) == 1
        assert len(list(session.scalars(select(Finding)).all())) == 3


def test_mysql_unrelated_integrity_error_does_not_trigger_replay(
    mysql_analysis_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with mysql_analysis_factory() as session, session.begin():
        session.add(
            AnalysisRun(
                id=_EXISTING_RUN_ID,
                job_id=OTHER_JOB_ID,
                repository_id=REPOSITORY_ID,
                commit_sha=COMMIT_SHA,
                status=ANALYSIS_STATUS_SUCCEEDED,
                trigger_type="manual",
                started_at=datetime.now(UTC).replace(tzinfo=None),
                completed_at=datetime.now(UTC).replace(tzinfo=None),
                error_message=None,
            )
        )
        session.add(
            Finding(
                id=_EXISTING_FINDING_ID,
                analysis_id=_EXISTING_RUN_ID,
                repository_id=REPOSITORY_ID,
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

    generated_ids = iter([_NEW_RUN_ID, _EXISTING_FINDING_ID])
    monkeypatch.setattr(
        analysis_persistence_service, "uuid4", lambda: next(generated_ids)
    )
    original_select = analysis_persistence_service.select

    def _select(entity: Any, *args: Any, **kwargs: Any):
        if entity is AnalysisRun and not args and not kwargs:
            return original_select(AnalysisRun).where(
                AnalysisRun.job_id == OTHER_JOB_ID
            )
        return original_select(entity, *args, **kwargs)

    monkeypatch.setattr(analysis_persistence_service, "select", _select)

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.persist_analysis_run_result(
            session_factory=mysql_analysis_factory,
            payload=_payload(),
            result=_result(),
            job_id=JOB_ID,
        )

    assert exc_info.value.code == "analysis_persistence_failed"
    assert exc_info.value.message == "Analysis results could not be persisted."
    assert exc_info.value.__cause__ is None
    with mysql_analysis_factory() as session:
        assert len(list(session.scalars(select(AnalysisRun)).all())) == 1
        assert len(list(session.scalars(select(Finding)).all())) == 1


def _mysql_finding_state(session_factory: sessionmaker[Session]):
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


def test_mysql_replay_rejects_complete_result_against_existing_failed_run(
    mysql_analysis_factory: sessionmaker[Session],
) -> None:
    first = analysis_run_handler.persist_analysis_run_result(
        session_factory=mysql_analysis_factory,
        payload=_payload(),
        result=_result(outcome="failed", findings=[]),
        job_id=JOB_ID,
    )
    assert first.status == ANALYSIS_STATUS_FAILED
    with mysql_analysis_factory() as session, session.begin():
        session.add(
            Finding(
                id=_EXISTING_FINDING_ID,
                analysis_id=first.id,
                repository_id=REPOSITORY_ID,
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
    findings_before = _mysql_finding_state(mysql_analysis_factory)

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.persist_analysis_run_result(
            session_factory=mysql_analysis_factory,
            payload=_payload(),
            result=_result(outcome="complete"),
            job_id=JOB_ID,
        )

    assert exc_info.value.code == "analysis_persistence_failed"
    assert exc_info.value.message == "Analysis results could not be persisted."
    assert exc_info.value.__cause__ is None
    with mysql_analysis_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
    assert len(runs) == 1
    assert runs[0].id == first.id
    assert runs[0].status == ANALYSIS_STATUS_FAILED
    assert runs[0].error_message == "static_analysis_unavailable"
    assert _mysql_finding_state(mysql_analysis_factory) == findings_before


def test_mysql_replay_rejects_failed_result_against_existing_succeeded_run(
    mysql_analysis_factory: sessionmaker[Session],
) -> None:
    first = analysis_run_handler.persist_analysis_run_result(
        session_factory=mysql_analysis_factory,
        payload=_payload(),
        result=_result(outcome="complete"),
        job_id=JOB_ID,
    )
    assert first.status == ANALYSIS_STATUS_SUCCEEDED
    findings_before = _mysql_finding_state(mysql_analysis_factory)
    assert len(findings_before) == 2

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.persist_analysis_run_result(
            session_factory=mysql_analysis_factory,
            payload=_payload(),
            result=_result(outcome="failed", findings=[]),
            job_id=JOB_ID,
        )

    assert exc_info.value.code == "analysis_persistence_failed"
    assert exc_info.value.message == "Analysis results could not be persisted."
    assert exc_info.value.__cause__ is None
    with mysql_analysis_factory() as session:
        runs = list(session.scalars(select(AnalysisRun)).all())
    assert len(runs) == 1
    assert runs[0].id == first.id
    assert runs[0].status == ANALYSIS_STATUS_SUCCEEDED
    assert runs[0].error_message is None
    assert _mysql_finding_state(mysql_analysis_factory) == findings_before
