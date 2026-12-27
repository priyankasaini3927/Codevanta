"""Atomic terminal-persistence tests using isolated scratch SQLite databases."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.analysis_config import (
    AIProviderConfig,
    AnalysisConfig,
    AnalysisLimits,
    StaticToolConfig,
)
from app.database.base import Base
from app.models.analysis_run import AnalysisRun
from app.models.finding import Finding
from app.schemas.analysis import (
    AnalysisSummary,
    RepositoryAnalysisResult,
    ValidatedFinding,
)
from app.services import analysis_persistence_service as persistence_module
from app.services import finding_pipeline as finding_pipeline_module
from app.services.analysis_persistence_service import (
    ANALYSIS_STATUS_FAILED,
    ANALYSIS_STATUS_SUCCEEDED,
    FINDING_STATUS_OPEN,
    AnalysisPersistenceError,
    AnalysisPersistenceService,
)
from app.services.code_analysis_service import (
    AnalysisExecutionError,
    CodeAnalysisService,
)
from app.services.finding_pipeline import redact_text
from app.services.static_analysis_service import StaticAnalysisResult

REPOSITORY_ID = "11111111-1111-1111-1111-111111111111"
COMMIT_SHA = "a" * 40


def make_config() -> AnalysisConfig:
    return AnalysisConfig(
        limits=AnalysisLimits(),
        static=StaticToolConfig(),
        ai=AIProviderConfig(),
    )


@pytest.fixture()
def session_factory() -> sessionmaker[Session]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(
        engine,
        tables=[AnalysisRun.__table__, Finding.__table__],
    )
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    yield factory
    engine.dispose()


def make_finding(fingerprint: str, rule_id: str = "S105") -> ValidatedFinding:
    return ValidatedFinding(
        repository_id=REPOSITORY_ID,
        source="ruff",
        rule_id=rule_id,
        title=rule_id,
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


def make_result(
    *,
    outcome: str = "complete",
    findings: list[ValidatedFinding] | None = None,
    error_message: str | None = None,
) -> RepositoryAnalysisResult:
    findings = findings or []
    now = datetime.now(UTC).replace(tzinfo=None)
    return RepositoryAnalysisResult(
        repository_id=REPOSITORY_ID,
        github_repo_id=424242,
        commit_sha=COMMIT_SHA,
        input_digest="a" * 64,
        understanding_digest="b" * 64,
        outcome=outcome,  # type: ignore[arg-type]
        findings=findings,
        summary=AnalysisSummary(
            files_analyzed=1,
            files_skipped=0,
            files_errored=0,
            raw_finding_count=len(findings),
            validated_finding_count=len(findings),
            analyzers=[],
            provider_name="noop",
        ),
        issues=[],
        error_message=error_message,
        started_at=now,
        completed_at=now,
    )


def test_successful_run_and_findings_are_persisted_atomically(
    session_factory: sessionmaker[Session],
) -> None:
    result = make_result(findings=[make_finding("a" * 64)])

    with session_factory() as session:
        with session.begin():
            persisted = AnalysisPersistenceService(session).persist_completed_result(result)
        runs = list(session.scalars(select(AnalysisRun)).all())
        findings = list(session.scalars(select(Finding)).all())

    assert persisted == 1
    assert result.summary.persisted_finding_count == 1
    assert len(runs) == 1
    assert runs[0].status == ANALYSIS_STATUS_SUCCEEDED
    assert runs[0].trigger_type == "manual"
    assert runs[0].error_message is None
    assert runs[0].repository_id == REPOSITORY_ID
    assert len(findings) == 1
    assert findings[0].analysis_id == runs[0].id
    assert findings[0].status == FINDING_STATUS_OPEN
    assert findings[0].severity == "medium"
    assert findings[0].category == "security"


def test_failed_run_has_no_findings_and_uses_safe_error(
    session_factory: sessionmaker[Session],
) -> None:
    result = make_result(
        outcome="failed",
        error_message="static_analysis_unavailable",
    )

    with session_factory() as session:
        with session.begin():
            AnalysisPersistenceService(session).persist_failed_result(result)
        runs = list(session.scalars(select(AnalysisRun)).all())
        findings = list(session.scalars(select(Finding)).all())

    assert len(runs) == 1
    assert runs[0].status == ANALYSIS_STATUS_FAILED
    assert runs[0].error_message == "static_analysis_unavailable"
    assert findings == []


def test_database_failure_rolls_back_run_and_findings(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    generated_ids = iter(
        [
            "11111111-1111-4111-8111-111111111111",
            "22222222-2222-4222-8222-222222222222",
            "22222222-2222-4222-8222-222222222222",
        ]
    )
    monkeypatch.setattr(persistence_module, "uuid4", lambda: next(generated_ids))
    result = make_result(
        findings=[
            make_finding("a" * 64, "S105"),
            make_finding("b" * 64, "B105"),
        ]
    )

    with session_factory() as session, pytest.raises(AnalysisPersistenceError), session.begin():
        AnalysisPersistenceService(session).persist_completed_result(result)

    with session_factory() as check:
        assert list(check.scalars(select(AnalysisRun)).all()) == []
        assert list(check.scalars(select(Finding)).all()) == []


def test_overlong_finding_is_rejected_before_transaction(
    session_factory: sessionmaker[Session],
) -> None:
    finding = make_finding("a" * 64)
    finding.rule_id = "X" * 101
    result = make_result(findings=[finding])

    with session_factory() as session:
        with pytest.raises(AnalysisPersistenceError), session.begin():
            AnalysisPersistenceService(session).persist_completed_result(result)
        assert list(session.scalars(select(AnalysisRun)).all()) == []


def test_secret_shaped_analyzer_description_is_redacted_before_persistence(
    session_factory: sessionmaker[Session],
) -> None:
    finding = make_finding("a" * 64)
    finding.description = 'password = "correct horse battery staple", host=example.com'
    result = make_result(findings=[finding])

    with session_factory() as session:
        with session.begin():
            AnalysisPersistenceService(session).persist_completed_result(result)
        stored = session.scalars(select(Finding)).one()

    assert "correct horse battery staple" not in stored.description
    assert "<redacted>" in stored.description
    assert "host=example.com" in stored.description
    assert stored.description == redact_text(finding.description, 4000)


@pytest.mark.parametrize(
    ("description", "secret"),
    [
        ('API_KEY = """supersecret123"""', "supersecret123"),
        ("API_KEY = '''supersecret123'''", "supersecret123"),
        ('{"password": "supersecret123"}', "supersecret123"),
        ("p\u00e4ssword=supersecret123", "supersecret123"),
        ('password="supersecret123', "supersecret123"),
        ('password=("short secret")', "short secret"),
        ("password=(supersecret\r\n123456), host=example.com", "123456"),
    ],
)
def test_persisted_finding_descriptions_never_retain_credentials(
    session_factory: sessionmaker[Session],
    description: str,
    secret: str,
) -> None:
    finding = make_finding("b" * 64)
    finding.description = description
    result = make_result(findings=[finding])

    with session_factory() as session:
        with session.begin():
            AnalysisPersistenceService(session).persist_completed_result(result)
        stored = session.scalars(select(Finding)).one()

    assert secret not in stored.description
    assert "<redacted>" in stored.description
    assert stored.description == redact_text(description, 4000)


@pytest.mark.parametrize(
    ("description", "fragments"),
    [
        (
            "password=(supersecret\n123456), host=example.com",
            ("supersecret", "123456"),
        ),
        (
            "password=(outer(\ninner)tail), host=example.com",
            ("outer", "inner", "tail"),
        ),
        (
            'password=("first \\"quoted\\"\nsecond"), host=example.com',
            ("first", "quoted", "second"),
        ),
        (
            "token=(\n    abcdefghijkl\n)\nhost=example.com",
            ("abcdefghijkl",),
        ),
    ],
)
def test_persisted_multiline_parenthesized_descriptions_never_retain_fragments(
    session_factory: sessionmaker[Session],
    description: str,
    fragments: tuple[str, ...],
) -> None:
    finding = make_finding("d" * 64)
    finding.description = description
    result = make_result(findings=[finding])

    with session_factory() as session:
        with session.begin():
            AnalysisPersistenceService(session).persist_completed_result(result)
        stored = session.scalars(select(Finding)).one()

    assert "<redacted>" in stored.description
    for fragment in fragments:
        assert fragment not in stored.description
    assert stored.description == redact_text(description, 4000)


def test_overlong_secret_description_is_rejected_before_persistence(
    session_factory: sessionmaker[Session],
) -> None:
    secret = "A" * 5000
    finding = make_finding("c" * 64)
    finding.description = f"password=({secret})"
    result = make_result(findings=[finding])

    with session_factory() as session:
        with pytest.raises(AnalysisPersistenceError), session.begin():
            AnalysisPersistenceService(session).persist_completed_result(result)
        assert list(session.scalars(select(Finding)).all()) == []
        assert list(session.scalars(select(AnalysisRun)).all()) == []


@pytest.mark.parametrize("nested", [False, True])
def test_overlong_boundary_crossing_description_is_rejected_before_persistence(
    session_factory: sessionmaker[Session],
    nested: bool,
) -> None:
    tail = "TAIL_AFTER_BOUND_778899"
    filler = "F" * finding_pipeline_module._MAX_VALUE_SCAN_CHARS
    prefix = "password=(((" if nested else "password=("
    close = ")))" if nested else ")"
    description = f"{prefix}{filler}\n{tail}{close}\nhost=example.com"
    finding = make_finding("d" * 64)
    finding.description = description
    result = make_result(findings=[finding])

    with session_factory() as session:
        with pytest.raises(AnalysisPersistenceError) as exc_info, session.begin():
            AnalysisPersistenceService(session).persist_completed_result(result)
        assert tail not in str(exc_info.value)
        assert list(session.scalars(select(Finding)).all()) == []
        assert list(session.scalars(select(AnalysisRun)).all()) == []


class FailingPersistence:
    def __init__(self) -> None:
        self.failed_calls = 0
        self.completed_calls = 0

    def persist_failed_result(
        self, result: Any, trigger_type: str, started_at: Any
    ) -> None:
        self.failed_calls += 1
        raise AnalysisPersistenceError(message="Terminal write failed.")

    def persist_completed_result(
        self, result: Any, trigger_type: str, started_at: Any
    ) -> int:
        self.completed_calls += 1
        raise AssertionError("A failed analysis must not persist completed findings.")


class StaticOnlyService:
    def __init__(self, result: StaticAnalysisResult) -> None:
        self.result = result

    def run(self, input_data: Any) -> StaticAnalysisResult:
        return self.result


def test_terminal_persistence_failure_is_not_retried_and_preserves_both_errors() -> (
    None
):
    persistence = FailingPersistence()

    service = CodeAnalysisService(
        config=make_config(),
        persistence=persistence,  # type: ignore[arg-type]
        static_service=StaticOnlyService(StaticAnalysisResult(False, False, [], [])),
    )

    with pytest.raises(AnalysisExecutionError) as exc_info:
        service.analyze(_valid_snapshot())

    error = exc_info.value
    assert error.code == "analysis_and_persistence_failed"
    assert error.analysis_code == "static_analysis_unavailable"
    assert error.persistence_code == "analysis_persistence_failed"
    assert persistence.failed_calls == 1
    assert persistence.completed_calls == 0


def test_unexpected_transaction_failure_is_normalized_and_rolls_back(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_flush() -> None:
        raise TypeError("driver-level type error with token=supersecret")

    with session_factory() as session:
        monkeypatch.setattr(session, "flush", fail_flush)
        service = CodeAnalysisService(
            config=make_config(),
            persistence=AnalysisPersistenceService(session),
            static_service=StaticOnlyService(StaticAnalysisResult(True, True, [], [])),
        )

        with pytest.raises(AnalysisExecutionError) as exc_info, session.begin():
            service.analyze(_valid_snapshot())

    error = exc_info.value
    assert error.code == "analysis_persistence_failed"
    assert error.analysis_code == "analysis_succeeded"
    assert error.persistence_code == "analysis_persistence_failed"
    assert "driver-level" not in str(error)
    assert "supersecret" not in str(error)

    with session_factory() as check:
        assert list(check.scalars(select(AnalysisRun)).all()) == []
        assert list(check.scalars(select(Finding)).all()) == []


def test_unexpected_identifier_failure_is_normalized_without_partial_rows(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_uuid() -> None:
        raise RuntimeError("id generator failed with secret=abc123")

    monkeypatch.setattr(persistence_module, "uuid4", fail_uuid)
    with session_factory() as session:
        service = CodeAnalysisService(
            config=make_config(),
            persistence=AnalysisPersistenceService(session),
            static_service=StaticOnlyService(StaticAnalysisResult(True, True, [], [])),
        )

        with pytest.raises(AnalysisExecutionError) as exc_info, session.begin():
            service.analyze(_valid_snapshot())

    error = exc_info.value
    assert error.code == "analysis_persistence_failed"
    assert "id generator failed" not in str(error)
    assert "abc123" not in str(error)

    with session_factory() as check:
        assert list(check.scalars(select(AnalysisRun)).all()) == []
        assert list(check.scalars(select(Finding)).all()) == []


def test_unexpected_persistence_failure_preserves_both_failure_codes() -> None:
    class UnexpectedFailingPersistence:
        def __init__(self) -> None:
            self.calls = 0

        def persist_failed_result(
            self, result: Any, trigger_type: str, started_at: Any
        ) -> None:
            self.calls += 1
            raise TypeError("sql parameters contain token=supersecret")

        def persist_completed_result(
            self, result: Any, trigger_type: str, started_at: Any
        ) -> None:
            raise AssertionError(
                "a failed analysis must not persist completed findings"
            )

    persistence = UnexpectedFailingPersistence()
    service = CodeAnalysisService(
        config=make_config(),
        persistence=persistence,  # type: ignore[arg-type]
        static_service=StaticOnlyService(StaticAnalysisResult(False, False, [], [])),
    )

    with pytest.raises(AnalysisExecutionError) as exc_info:
        service.analyze(_valid_snapshot())

    error = exc_info.value
    assert error.code == "analysis_and_persistence_failed"
    assert error.analysis_code == "static_analysis_unavailable"
    assert error.persistence_code == "analysis_persistence_failed"
    assert "supersecret" not in str(error)
    assert persistence.calls == 1


def test_caller_owned_transaction_is_active_and_not_committed_by_service(
    session_factory: sessionmaker[Session],
) -> None:
    result = make_result(findings=[make_finding("1" * 64)])
    commits: list[str] = []
    engine = session_factory.kw["bind"]
    from sqlalchemy import event

    def _count_commit(conn):  # type: ignore[no-untyped-def]
        commits.append("commit")

    event.listen(engine, "commit", _count_commit)
    try:
        with session_factory() as session:
            session.begin()
            assert session.in_transaction()
            persisted = AnalysisPersistenceService(session).persist_completed_result(result)
            # Service must not commit the caller-owned transaction.
            assert session.in_transaction()
            assert persisted == 1
            assert commits == []
            session.rollback()
            assert not session.in_transaction()
    finally:
        event.remove(engine, "commit", _count_commit)

    assert commits == []


def test_caller_rollback_discards_run_and_findings_together() -> None:
    # Use SQLite's explicit-BEGIN setup so SAVEPOINT/RELEASE inside the service
    # stays nested in the caller-owned transaction instead of ending it.
    from sqlalchemy import event

    result = make_result(findings=[make_finding("4" * 64)])
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _do_connect(dbapi_connection, connection_record):  # type: ignore[no-untyped-def]
        dbapi_connection.isolation_level = None

    @event.listens_for(engine, "begin")
    def _do_begin(conn):  # type: ignore[no-untyped-def]
        conn.exec_driver_sql("BEGIN")

    Base.metadata.create_all(
        engine,
        tables=[AnalysisRun.__table__, Finding.__table__],
    )
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    commits: list[str] = []
    event.listen(engine, "commit", lambda conn: commits.append("commit"))
    try:
        with factory() as session:
            session.begin()
            assert session.in_transaction()
            assert AnalysisPersistenceService(session).persist_completed_result(result) == 1
            assert session.in_transaction()
            assert commits == []
            # Both writes exist inside the caller-owned uncommitted transaction.
            assert len(list(session.scalars(select(AnalysisRun)).all())) == 1
            assert len(list(session.scalars(select(Finding)).all())) == 1
            session.rollback()
            assert not session.in_transaction()

        # A separate session verifies neither AnalysisRun nor Finding survived.
        with factory() as check:
            assert list(check.scalars(select(AnalysisRun)).all()) == []
            assert list(check.scalars(select(Finding)).all()) == []
    finally:
        engine.dispose()

    assert commits == []


def test_caller_commit_persists_run_and_findings_together(
    session_factory: sessionmaker[Session],
) -> None:
    result = make_result(findings=[make_finding("2" * 64), make_finding("3" * 64, "B105")])

    with session_factory() as session:
        with session.begin():
            persisted = AnalysisPersistenceService(session).persist_completed_result(result)
            assert session.in_transaction()
        assert not session.in_transaction()  # caller-owned commit via begin() context

    with session_factory() as check:
        runs = list(check.scalars(select(AnalysisRun)).all())
        findings = list(check.scalars(select(Finding)).all())
    assert persisted == 2
    assert len(runs) == 1
    assert len(findings) == 2


def test_conflict_recovery_does_not_rollback_or_close_caller_session(
    session_factory: sessionmaker[Session],
) -> None:
    job_id = "11111111-1111-4111-8111-111111111111"
    result = make_result(findings=[make_finding("5" * 64)])

    # Existing terminal winner row (same identity) in a separate committed tx.
    with session_factory() as winner, winner.begin():
        winner.add(
            AnalysisRun(
                id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                job_id=job_id,
                repository_id=REPOSITORY_ID,
                commit_sha=COMMIT_SHA,
                status=ANALYSIS_STATUS_SUCCEEDED,
                trigger_type="manual",
                started_at=datetime.now(UTC).replace(tzinfo=None),
                completed_at=datetime.now(UTC).replace(tzinfo=None),
                error_message=None,
            )
        )

    with session_factory() as session:
        with session.begin():
            identity = AnalysisPersistenceService(
                session, session_factory=session_factory
            ).persist_terminal_result(result, job_id=job_id)
            # Replay returned; caller-owned tx must still be active/usable.
            assert session.in_transaction()
            assert identity.job_id == job_id
            assert identity.status == ANALYSIS_STATUS_SUCCEEDED
            # Prove caller session is still usable after conflict recovery.
            session.execute(select(1)).scalar_one()
        # caller commit succeeds
        assert not session.in_transaction()

    with session_factory() as check:
        runs = list(check.scalars(select(AnalysisRun)).all())
        findings = list(check.scalars(select(Finding)).all())
    assert len(runs) == 1
    assert runs[0].id == "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    assert findings == []


def test_conflict_recovery_queued_winner_fails_safely_without_closing_caller_session(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job_id = "22222222-2222-4222-8222-222222222222"
    result = make_result(findings=[make_finding("6" * 64)])

    # Existing queued winner row (same identity). Force the pre-insert lookup to
    # miss so the insert hits uq_analysis_runs_job_id and recovery takes the
    # fresh-session read-only replay path (must fail safely and not transition).
    with session_factory() as winner, winner.begin():
        winner.add(
            AnalysisRun(
                id="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
                job_id=job_id,
                repository_id=REPOSITORY_ID,
                commit_sha=COMMIT_SHA,
                status="queued",
                trigger_type="manual",
                started_at=None,
                completed_at=None,
                error_message=None,
            )
        )

    real_load = AnalysisPersistenceService._load_existing_run_for_job

    def _miss_once(self, jid, *, for_update):  # type: ignore[no-untyped-def]
        if jid == job_id:
            monkeypatch.setattr(AnalysisPersistenceService, "_load_existing_run_for_job", real_load)
            return None
        return real_load(self, jid, for_update=for_update)

    monkeypatch.setattr(AnalysisPersistenceService, "_load_existing_run_for_job", _miss_once)

    with session_factory() as session:
        session.begin()
        with pytest.raises(AnalysisPersistenceError):
            AnalysisPersistenceService(
                session, session_factory=session_factory
            ).persist_terminal_result(result, job_id=job_id)
        # Savepoint isolated the conflict; caller-owned tx remains active.
        assert session.in_transaction()
        session.execute(select(1)).scalar_one()
        session.rollback()

    with session_factory() as check:
        runs = list(check.scalars(select(AnalysisRun)).all())
        findings = list(check.scalars(select(Finding)).all())
    assert len(runs) == 1
    assert runs[0].status == "queued"
    assert runs[0].completed_at is None
    assert findings == []

def _valid_snapshot():
    import textwrap

    from app.schemas.repository_code import RepositoryCodeSnapshot, RepositorySourceFile

    source = textwrap.dedent("print(1)\n")
    file = RepositorySourceFile(
        repository_id=REPOSITORY_ID,
        github_repo_id=424242,
        repository_name="codevanta-test",
        commit_sha=COMMIT_SHA,
        file_path="pkg/a.py",
        file_name="a.py",
        file_extension=".py",
        detected_language="Python",
        file_size=len(source.encode("utf-8")),
        source_content=source,
        directory_hierarchy=["pkg"],
    )
    return RepositoryCodeSnapshot(
        repository_id=REPOSITORY_ID,
        github_repo_id=424242,
        repository_name="codevanta-test",
        repository_full_name="acme/codevanta-test",
        commit_sha=COMMIT_SHA,
        files=[file],
        skipped_files=[],
        total_tree_entries=3,
        selected_file_count=1,
        retrieved_file_count=1,
    )
