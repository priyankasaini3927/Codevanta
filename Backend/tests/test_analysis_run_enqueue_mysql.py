"""Opt-in real MySQL integration tests for Day 8 / M10 transaction lifecycle.

Exercises ``enqueue_analysis_run`` and ``AnalysisPersistenceService`` against an
isolated loopback scratch database validated by ``tests.mysql_test_support``.
No SQLite substitute, fabricated IntegrityError, or mocked locking read is used
for MySQL claims. Schema is created with Alembic (not ``Base.metadata.create_all``)
so the real migrations, binary collation, and unique constraints are verified.

Run with ``CODEVANTA_TEST_MYSQL_URL`` set to an approved
``codevanta_enqueue_test_*`` scratch database; otherwise every test skips.
"""

from __future__ import annotations

import faulthandler
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import delete, event, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.models.analysis_run import AnalysisRun
from app.models.finding import Finding
from app.models.job import Job
from app.schemas.analysis import (
    AnalysisSummary,
    RepositoryAnalysisResult,
    ValidatedFinding,
)
from app.services import analysis_run_enqueue_service
from app.services.analysis_persistence_service import (
    ANALYSIS_STATUS_SUCCEEDED,
    FINDING_STATUS_OPEN,
    AnalysisPersistenceService,
)
from app.services.analysis_run_enqueue_service import enqueue_analysis_run
from tests.mysql_test_support import (
    assert_alembic_ok,
    create_scratch_engine,
    mysql_scratch_url,
    reset_scratch_database,
    run_alembic,
)

REPO_ID = "11111111-1111-4111-8111-111111111111"
USER_ID = "33333333-3333-4333-8333-333333333333"
OTHER_USER_ID = "33333333-3333-4333-8333-444444444444"
COMMIT_SHA = "a" * 40
INSTALLATION_ID = "77777777-7777-4777-8777-777777777777"
BARRIER_TIMEOUT_SECONDS = 10
TASK_TIMEOUT_SECONDS = 30


@pytest.fixture(scope="module")
def mysql_engine():
    url = mysql_scratch_url()
    engine = create_scratch_engine(
        url,
        pool_size=8,
        max_overflow=0,
        pool_pre_ping=True,
        pool_recycle=1800,
    )
    @event.listens_for(engine, "connect")
    def _bound_lock_wait(dbapi_connection, _connection_record) -> None:
        # Keep any unexpected InnoDB lock wait short so tests cannot hang.
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("SET SESSION innodb_lock_wait_timeout = 2")
        finally:
            cursor.close()

    try:
        reset_scratch_database(engine)
        assert_alembic_ok(run_alembic(url, "upgrade", "head"))
        # Required foreign-key parents for jobs-independent analysis_runs FK and
        # findings.repository_id FK, matching the existing MySQL persistence suite.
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
                {"id": REPO_ID, "installation_id": INSTALLATION_ID},
            )
        yield engine
    finally:
        reset_scratch_database(engine)
        engine.dispose()


@pytest.fixture
def mysql_factory(mysql_engine) -> sessionmaker[Session]:
    # Clean only child tables in FK-safe order; parent fixture rows stay intact.
    with mysql_engine.begin() as connection:
        connection.execute(text("DELETE FROM findings"))
        connection.execute(text("DELETE FROM analysis_runs"))
        connection.execute(text("DELETE FROM jobs"))
    return sessionmaker(
        bind=mysql_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )


def _key() -> str:
    return f"analysis-run:{uuid4()}"


def _enqueue(
    factory: sessionmaker[Session],
    *,
    idempotency_key: str,
    user_id: str = USER_ID,
    commit_sha: str = COMMIT_SHA,
) -> str:
    with factory() as session, session.begin():
        job = enqueue_analysis_run(
            session,
            repository_id=REPO_ID,
            user_id=user_id,
            commit_sha=commit_sha,
            idempotency_key=idempotency_key,
            max_attempts=3,
        )
        # Caller owns the transaction; the service must not commit it.
        assert session.in_transaction()
        return job.id


def _rows(
    factory: sessionmaker[Session],
) -> tuple[list[Job], list[AnalysisRun], list[Finding]]:
    with factory() as session:
        return (
            list(session.scalars(select(Job)).all()),
            list(session.scalars(select(AnalysisRun)).all()),
            list(session.scalars(select(Finding)).all()),
        )


def _run_for_job(factory: sessionmaker[Session], job_id: str) -> AnalysisRun:
    with factory() as session:
        run = session.scalar(select(AnalysisRun).where(AnalysisRun.job_id == job_id))
        assert run is not None
        return run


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
    *, findings: list[ValidatedFinding] | None = None
) -> RepositoryAnalysisResult:
    now = datetime.now(UTC).replace(tzinfo=None)
    selected = (
        findings if findings is not None else [_finding("a" * 64), _finding("b" * 64)]
    )
    return RepositoryAnalysisResult(
        repository_id=REPO_ID,
        github_repo_id=42,
        commit_sha=COMMIT_SHA,
        input_digest="c" * 64,
        understanding_digest="d" * 64,
        outcome="complete",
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
        error_message=None,
        started_at=now,
        completed_at=now,
    )


def _persist_terminal(
    factory: sessionmaker[Session], *, job_id: str, rollback: bool = False
):
    with factory() as session, session.begin():
        identity = AnalysisPersistenceService(
            session, session_factory=factory
        ).persist_terminal_result(_result(), job_id=job_id)
        assert session.in_transaction()  # caller still owns the transaction
        if rollback:
            session.rollback()
    return identity


def _assert_repeatable_read(mysql_engine) -> str:
    with mysql_engine.connect() as connection:
        isolation = (
            str(connection.execute(text("SELECT @@transaction_isolation")).scalar_one())
            .strip()
            .upper()
        )
    assert isolation == "REPEATABLE-READ", (
        f"Expected MySQL transaction isolation REPEATABLE-READ, got {isolation!r}."
    )
    return isolation


# --- M10.1: Real MySQL enqueue lifecycle ---


def test_mysql_enqueue_creates_one_job_and_one_queued_analysis_run(
    mysql_factory: sessionmaker[Session],
) -> None:
    key = _key()

    job_id = _enqueue(mysql_factory, idempotency_key=key)

    jobs, runs, findings = _rows(mysql_factory)
    assert len(jobs) == 1
    assert len(runs) == 1
    assert findings == []
    job, run = jobs[0], runs[0]
    assert job.id == job_id
    assert job.job_type == "analysis_run"
    assert job.status == "queued"
    assert job.idempotency_key == key
    assert job.payload == {
        "repository_id": REPO_ID,
        "user_id": USER_ID,
        "commit_sha": COMMIT_SHA,
    }
    assert run.job_id == job.id
    assert run.repository_id == REPO_ID
    assert run.commit_sha == COMMIT_SHA
    assert run.status == "queued"
    assert run.trigger_type == "manual"
    assert run.started_at is None
    assert run.completed_at is None
    assert run.error_message is None


# --- M10.2: Caller-owned transaction rollback ---


def test_mysql_caller_rollback_removes_job_and_analysis_run(
    mysql_factory: sessionmaker[Session],
) -> None:
    with mysql_factory() as session, session.begin():
        job = enqueue_analysis_run(
            session,
            repository_id=REPO_ID,
            user_id=USER_ID,
            commit_sha=COMMIT_SHA,
            idempotency_key=_key(),
            max_attempts=3,
        )
        assert session.in_transaction()
        assert session.scalar(
            select(AnalysisRun).where(AnalysisRun.job_id == job.id)
        ) is not None
        session.rollback()

    jobs, runs, findings = _rows(mysql_factory)
    assert jobs == []
    assert runs == []
    assert findings == []


# --- M10.3: Duplicate idempotent request ---


def test_mysql_duplicate_enqueue_reuses_job_and_analysis_run(
    mysql_factory: sessionmaker[Session],
) -> None:
    key = _key()
    first_job_id = _enqueue(mysql_factory, idempotency_key=key)
    first_run = _run_for_job(mysql_factory, first_job_id)

    second_job_id = _enqueue(mysql_factory, idempotency_key=key)
    second_run = _run_for_job(mysql_factory, second_job_id)

    assert second_job_id == first_job_id
    assert second_run.id == first_run.id
    assert second_run.created_at == first_run.created_at
    jobs, runs, findings = _rows(mysql_factory)
    assert len(jobs) == 1
    assert len(runs) == 1
    assert findings == []
    assert runs[0].status == "queued"


# --- M10.4: Real MySQL duplicate-key error structure ---


def test_mysql_duplicate_key_error_identifies_only_job_id_constraint(
    mysql_factory: sessionmaker[Session],
) -> None:
    job_id = _enqueue(mysql_factory, idempotency_key=_key())
    existing = _run_for_job(mysql_factory, job_id)
    insert_run = (
        "INSERT INTO analysis_runs "
        "(id, job_id, repository_id, commit_sha, status, trigger_type) "
        "VALUES (:id, :job, :repo, :sha, 'queued', 'manual')"
    )

    with mysql_factory() as session:
        with pytest.raises(IntegrityError) as job_conflict, session.begin():
            session.execute(
                text(insert_run),
                {
                    "id": str(uuid4()),
                    "job": job_id,
                    "repo": REPO_ID,
                    "sha": COMMIT_SHA,
                },
            )
        args = job_conflict.value.orig.args
        assert args[0] == 1062
        assert isinstance(args[1], str)
        assert "uq_analysis_runs_job_id" in args[1]
        assert (
            analysis_run_enqueue_service._is_analysis_run_job_id_conflict(
                job_conflict.value, session
            )
            is True
        )

        # Real MySQL 1062 for a different unique constraint (PRIMARY on id)
        # must never be mistaken for the AnalysisRun job-ID conflict.
        with pytest.raises(IntegrityError) as pk_conflict, session.begin():
            session.execute(
                text(insert_run),
                {
                    "id": existing.id,
                    "job": str(uuid4()),
                    "repo": REPO_ID,
                    "sha": COMMIT_SHA,
                },
            )
        pk_args = pk_conflict.value.orig.args
        assert pk_args[0] == 1062
        assert "PRIMARY" in pk_args[1]
        assert (
            analysis_run_enqueue_service._is_analysis_run_job_id_conflict(
                pk_conflict.value, session
            )
            is False
        )

    jobs, runs, findings = _rows(mysql_factory)
    assert len(jobs) == 1
    assert len(runs) == 1
    assert runs[0].id == existing.id
    assert findings == []


# --- M10.5: Deterministic concurrent unique-key race via the public service ---


def test_mysql_concurrent_enqueue_recovers_winning_analysis_run(
    mysql_engine, mysql_factory: sessionmaker[Session]
) -> None:
    """Two independent sessions race through public ``enqueue_analysis_run``.

    Under MySQL REPEATABLE READ the loser's snapshot predates the winner's
    commit, so its plain AnalysisRun SELECT sees no row and its insert hits the
    real ``uq_analysis_runs_job_id`` 1062 conflict. The service then isolates the
    conflict with a SAVEPOINT and recovers the winner via ``SELECT ... FOR UPDATE``.
    Database events coordinate the race without sleeps or service mocks.
    """
    isolation = _assert_repeatable_read(mysql_engine)
    assert isolation == "REPEATABLE-READ"
    key = _key()

    class _RaceCoordinator:
        """Separate successful DB-event signals from failure/abort wakeups."""

        def __init__(self) -> None:
            self._cond = threading.Condition()
            self._success: dict[str, bool] = {
                "winner_inserted_run": False,
                "loser_snapshot_ready": False,
                "loser_attempted_job_insert": False,
                "allow_winner_commit": False,
            }
            self.failure: BaseException | None = None

        def signal(self, name: str) -> None:
            """Record a real DB/ordering event; never called by cleanup."""
            with self._cond:
                if self.failure is None:
                    self._success[name] = True
                    self._cond.notify_all()

        def fail(self, exc: BaseException) -> None:
            """Broadcast the first failure, preserving the original exception."""
            with self._cond:
                if self.failure is None:
                    self.failure = exc
                self._cond.notify_all()

        def abort_wakeup(self) -> None:
            """Wake waiting threads during cleanup without setting any success."""
            with self._cond:
                self._cond.notify_all()

        def barrier(self, name: str) -> bool:
            """Wait for one success signal; False on peer failure or timeout."""
            deadline = time.monotonic() + BARRIER_TIMEOUT_SECONDS
            with self._cond:
                while not self._success[name]:
                    if self.failure is not None:
                        return False
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        self.fail(TimeoutError(f"Timed out waiting for {name}"))
                        return False
                    self._cond.wait(timeout=remaining)
                return self.failure is None

    state = _RaceCoordinator()
    thread_ids: dict[str, int] = {}
    statements: dict[str, list[str]] = {"winner": [], "loser": []}
    lock = threading.Lock()

    def _before_cursor(_conn, _cursor, statement, *_args) -> None:
        ident = threading.get_ident()
        with lock:
            role = next(
                (name for name, tid in thread_ids.items() if tid == ident), None
            )
            if role is not None:
                statements[role].append(str(statement).strip())
            if role == "loser" and str(statement).lstrip().upper().startswith(
                "INSERT INTO JOBS"
            ):
                state.signal("loser_attempted_job_insert")

    def _after_cursor(_conn, _cursor, statement, *_args) -> None:
        ident = threading.get_ident()
        with lock:
            role = next(
                (name for name, tid in thread_ids.items() if tid == ident), None
            )
        upper = str(statement).lstrip().upper()
        if role == "winner" and upper.startswith("INSERT INTO ANALYSIS_RUNS"):
            state.signal("winner_inserted_run")
        if (
            role == "loser"
            and upper.startswith("SELECT")
            and "FROM JOBS" in upper
        ):
            state.signal("loser_snapshot_ready")

    def _run(role: str) -> tuple[str, str, datetime]:
        with lock:
            thread_ids[role] = threading.get_ident()
        try:
            with mysql_factory() as session, session.begin():
                job = enqueue_analysis_run(
                    session,
                    repository_id=REPO_ID,
                    user_id=USER_ID,
                    commit_sha=COMMIT_SHA,
                    idempotency_key=key,
                    max_attempts=3,
                )
                # Under REPEATABLE READ the loser's plain snapshot predates the
                # winner's commit; a locking read observes the recovered row.
                run = session.scalar(
                    select(AnalysisRun)
                    .where(AnalysisRun.job_id == job.id)
                    .with_for_update()
                )
                assert run is not None
                if role == "winner":
                    if not state.barrier("winner_inserted_run"):
                        raise AssertionError("Winner aborted before inserted-run signal")
                    if not state.barrier("loser_snapshot_ready"):
                        raise AssertionError("Winner aborted before loser-snapshot signal")
                    if not state.barrier("loser_attempted_job_insert"):
                        raise AssertionError("Winner aborted before loser-insert signal")
                # Winner holds its uncommitted rows until the loser's snapshot is
                # established and the loser is blocked on the jobs unique index.
                if not state.barrier("allow_winner_commit"):
                    raise AssertionError(f"{role} aborted before commit release")
                return job.id, run.id, run.created_at
        except BaseException as exc:
            state.fail(exc)
            raise

    futures: list[Future[tuple[str, str, datetime]]] = []
    registered_events: list[str] = []
    try:
        event.listen(mysql_engine, "before_cursor_execute", _before_cursor)
        registered_events.append("before_cursor_execute")
        event.listen(mysql_engine, "after_cursor_execute", _after_cursor)
        registered_events.append("after_cursor_execute")

        with ThreadPoolExecutor(max_workers=2) as pool:
            winner_future = pool.submit(_run, "winner")
            futures.append(winner_future)
            ordered = state.barrier("winner_inserted_run")
            if ordered:
                loser_future = pool.submit(_run, "loser")
                futures.append(loser_future)
                ordered = state.barrier("loser_snapshot_ready") and state.barrier(
                    "loser_attempted_job_insert"
                )
            if ordered:
                state.signal("allow_winner_commit")

            # Always collect every submitted future; re-raise the first recorded
            # failure so the original worker exception is never masked by an abort.
            for future in futures:
                try:
                    future.result(timeout=TASK_TIMEOUT_SECONDS)
                except BaseException as exc:  # noqa: BLE001 - re-raised below
                    state.fail(exc)
            if state.failure is not None:
                raise state.failure

        winner_job_id, winner_run_id, winner_created_at = winner_future.result()
        loser_job_id, loser_run_id, loser_created_at = loser_future.result()
    finally:
        # Cleanup wakes any waiting thread without pretending an event occurred.
        state.abort_wakeup()
        if "before_cursor_execute" in registered_events:
            event.remove(mysql_engine, "before_cursor_execute", _before_cursor)
        if "after_cursor_execute" in registered_events:
            event.remove(mysql_engine, "after_cursor_execute", _after_cursor)

    assert loser_job_id == winner_job_id
    assert loser_run_id == winner_run_id
    assert loser_created_at == winner_created_at

    # Actual recovery path executed by the loser's transactions: job-id conflict
    # -> SAVEPOINT rollback -> locking SELECT ... FOR UPDATE on analysis_runs.
    loser_sql = statements["loser"]
    assert any(sql.startswith("INSERT INTO analysis_runs") for sql in loser_sql)
    assert any(sql.startswith("SAVEPOINT") for sql in loser_sql)
    assert any(sql.startswith("ROLLBACK TO SAVEPOINT") for sql in loser_sql)
    assert any(
        sql.startswith("SELECT")
        and "FROM analysis_runs" in sql
        and "FOR UPDATE" in sql
        for sql in loser_sql
    )

    jobs, runs, findings = _rows(mysql_factory)
    assert len(jobs) == 1
    assert len(runs) == 1
    assert findings == []
    assert jobs[0].id == winner_job_id
    assert runs[0].id == winner_run_id
    assert runs[0].created_at == winner_created_at
    assert runs[0].job_id == winner_job_id
    assert runs[0].status == "queued"


# --- M10.6: Terminal persistence on MySQL ---


def test_mysql_terminal_persistence_transitions_queued_run_in_place(
    mysql_factory: sessionmaker[Session],
) -> None:
    job_id = _enqueue(mysql_factory, idempotency_key=_key())
    queued = _run_for_job(mysql_factory, job_id)

    identity = _persist_terminal(mysql_factory, job_id=job_id)

    jobs, runs, findings = _rows(mysql_factory)
    assert len(jobs) == 1
    assert len(runs) == 1
    run = runs[0]
    assert identity.id == queued.id
    assert identity.status == ANALYSIS_STATUS_SUCCEEDED
    assert run.id == queued.id
    assert run.created_at == queued.created_at
    assert run.job_id == job_id
    assert run.repository_id == REPO_ID
    assert run.commit_sha == COMMIT_SHA
    assert run.status == ANALYSIS_STATUS_SUCCEEDED
    assert run.error_message is None
    assert run.started_at is not None
    assert run.completed_at is not None
    assert run.started_at <= run.completed_at
    assert len(findings) == 2
    assert {finding.analysis_id for finding in findings} == {queued.id}
    assert {finding.status for finding in findings} == {FINDING_STATUS_OPEN}


# --- M10.7: Terminal persistence rollback and replay ---


def test_mysql_terminal_persistence_rollback_removes_transition_and_findings(
    mysql_factory: sessionmaker[Session],
) -> None:
    job_id = _enqueue(mysql_factory, idempotency_key=_key())
    queued = _run_for_job(mysql_factory, job_id)

    _persist_terminal(mysql_factory, job_id=job_id, rollback=True)

    jobs, runs, findings = _rows(mysql_factory)
    assert len(jobs) == 1
    assert len(runs) == 1
    run = runs[0]
    assert run.id == queued.id
    assert run.created_at == queued.created_at
    assert run.status == "queued"
    assert run.started_at is None
    assert run.completed_at is None
    assert run.error_message is None
    assert findings == []


def test_mysql_terminal_persistence_replay_does_not_duplicate_rows_or_findings(
    mysql_factory: sessionmaker[Session],
) -> None:
    """Replaying an existing terminal AnalysisRun must preserve identity
    and findings without duplicating rows."""
    job_id = _enqueue(mysql_factory, idempotency_key=_key())
    queued = _run_for_job(mysql_factory, job_id)

    first = _persist_terminal(mysql_factory, job_id=job_id)
    _, _, findings_after_first = _rows(mysql_factory)

    with mysql_factory() as session, session.begin():
        second = AnalysisPersistenceService(
            session, session_factory=mysql_factory
        ).persist_terminal_result(_result(), job_id=job_id)

    assert second == first
    assert second.id == queued.id
    jobs, runs, findings_after_second = _rows(mysql_factory)
    assert len(jobs) == 1
    assert len(runs) == 1
    assert runs[0].id == queued.id
    assert runs[0].created_at == queued.created_at
    assert runs[0].status == ANALYSIS_STATUS_SUCCEEDED
    assert [f.id for f in findings_after_second] == [
        f.id for f in findings_after_first
    ]
    assert len(findings_after_second) == 2
    assert {f.analysis_id for f in findings_after_second} == {queued.id}


def test_mysql_concurrent_terminal_persistence_conflict_recovers_on_caller_session(
    mysql_engine, mysql_factory: sessionmaker[Session]
) -> None:
    """A real MySQL 1062 conflict recovers on the caller-owned Session.

    The loser uses READ COMMITTED so its missing-key ``SELECT ... FOR UPDATE``
    takes no gap lock, while the winner uses fixture-default REPEATABLE READ.
    Coordinated SQLAlchemy events pause the loser immediately before its
    AnalysisRun INSERT until the winner has committed, producing a genuine
    ``uq_analysis_runs_job_id`` duplicate-key error, SAVEPOINT rollback, and
    single-session ``populate_existing``/``FOR UPDATE`` replay.
    """
    assert _assert_repeatable_read(mysql_engine) == "REPEATABLE-READ"
    job_id = _enqueue(mysql_factory, idempotency_key=_key())
    # Remove the queued run so both terminal-persistence lookups genuinely miss
    # while the Job remains intact.
    with mysql_factory() as setup_session, setup_session.begin():
        setup_session.execute(delete(Finding))
        setup_session.execute(
            delete(AnalysisRun).where(AnalysisRun.job_id == job_id)
        )
    jobs_before, runs_before, findings_before = _rows(mysql_factory)
    assert len(jobs_before) == 1
    assert runs_before == []
    assert findings_before == []

    class _Coordinator:
        """Separate successful DB-event signals from failure/abort wakeups."""

        def __init__(self) -> None:
            self._cond = threading.Condition()
            self._success: dict[str, bool] = {
                "loser_lookup_missed": False,
                "loser_about_to_insert": False,
                "winner_lookup_missed": False,
                "winner_inserted_run": False,
                "winner_committed": False,
                "allow_loser_insert": False,
            }
            self.failure: BaseException | None = None

        def signal(self, name: str) -> None:
            with self._cond:
                if self.failure is None:
                    self._success[name] = True
                    self._cond.notify_all()

        def fail(self, exc: BaseException) -> None:
            with self._cond:
                if self.failure is None:
                    self.failure = exc
                self._cond.notify_all()

        def abort_wakeup(self) -> None:
            with self._cond:
                self._cond.notify_all()

        def barrier(self, name: str) -> bool:
            deadline = time.monotonic() + BARRIER_TIMEOUT_SECONDS
            with self._cond:
                while not self._success[name]:
                    if self.failure is not None:
                        return False
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        self.fail(TimeoutError(f"Timed out waiting for {name}"))
                        return False
                    self._cond.wait(timeout=remaining)
                return self.failure is None

    state = _Coordinator()
    thread_ids: dict[str, int] = {}
    statements: dict[str, list[str]] = {"winner": [], "loser": []}
    finding_rows_submitted: dict[str, int] = {"winner": 0, "loser": 0}
    isolation: dict[str, str] = {}
    lookups_seen: dict[str, int] = {"winner": 0, "loser": 0}
    db_errors: list[tuple[str, object, str]] = []
    recovery_execution_options: list[dict[str, object]] = []
    loser_observations: dict[str, bool] = {}
    factory_calls = 0
    lock = threading.Lock()

    def _spy_factory() -> Session:
        nonlocal factory_calls
        factory_calls += 1
        return mysql_factory()

    def _bound_mdl_wait(connection) -> int:
        """Capture and bound SESSION lock_wait_timeout before worker tx starts."""
        with connection.begin():
            original = int(
                connection.execute(
                    text("SELECT @@SESSION.lock_wait_timeout")
                ).scalar_one()
            )
            connection.execute(text("SET SESSION lock_wait_timeout = 2"))
        return original

    def _restore_mdl_wait(connection, original: int, *, suppress_error: bool) -> None:
        """Restore SESSION lock_wait_timeout before returning connection to pool."""
        try:
            with connection.begin():
                connection.execute(
                    text(f"SET SESSION lock_wait_timeout = {original}")
                )
        except BaseException:
            try:
                # Discard the connection so modified session state cannot be
                # returned to the pool.
                connection.invalidate()
            except BaseException:  # noqa: BLE001, S110 - never mask original error
                pass
            if not suppress_error:
                raise

    def _before_cursor(
        _conn, _cursor, statement, parameters, _context, executemany
    ) -> None:
        ident = threading.get_ident()
        upper = str(statement).lstrip().upper()
        with lock:
            role = next(
                (name for name, tid in thread_ids.items() if tid == ident), None
            )
            if role is not None:
                statements[role].append(str(statement).strip())
                if upper.startswith("INSERT INTO FINDINGS"):
                    finding_rows_submitted[role] += (
                        len(parameters) if executemany else 1
                    )
            should_pause = role == "loser" and upper.startswith(
                "INSERT INTO ANALYSIS_RUNS"
            )
        # Never wait while holding the statement-log lock.
        if should_pause:
            state.signal("loser_about_to_insert")
            if not state.barrier("allow_loser_insert"):
                raise AssertionError("Loser aborted before insert release")

    def _after_cursor(_conn, _cursor, statement, *_args) -> None:
        ident = threading.get_ident()
        upper = str(statement).lstrip().upper()
        with lock:
            role = next(
                (name for name, tid in thread_ids.items() if tid == ident), None
            )
            if role is None:
                return
            is_locking_lookup = (
                upper.startswith("SELECT")
                and "FROM ANALYSIS_RUNS" in upper
                and "FOR UPDATE" in upper
            )
            if is_locking_lookup:
                lookups_seen[role] += 1
        if is_locking_lookup and lookups_seen[role] == 1:
            state.signal(f"{role}_lookup_missed")
        if role == "winner" and upper.startswith("INSERT INTO ANALYSIS_RUNS"):
            state.signal("winner_inserted_run")

    def _handle_error(context) -> None:
        ident = threading.get_ident()
        with lock:
            role = next(
                (name for name, tid in thread_ids.items() if tid == ident), None
            )
            if role is None:
                return
            original = getattr(context, "original_exception", None)
            args = getattr(original, "args", ())
            db_errors.append(
                (role, args[0] if args else None, str(args[1]) if len(args) > 1 else "")
            )

    def _orm_execute(orm_execute_state) -> None:
        ident = threading.get_ident()
        with lock:
            role = next(
                (name for name, tid in thread_ids.items() if tid == ident), None
            )
            if (
                role == "loser"
                and orm_execute_state.is_select
                and any(errno == 1062 for _, errno, _ in db_errors)
            ):
                recovery_execution_options.append(dict(orm_execute_state.execution_options))

    def _run_loser():
        with lock:
            thread_ids["loser"] = threading.get_ident()
        try:
            with mysql_engine.connect().execution_options(
                isolation_level="READ COMMITTED"
            ) as connection:
                original_lock_wait_timeout = _bound_mdl_wait(connection)
                failed = True
                try:
                    with (
                        Session(
                            bind=connection,
                            autoflush=False,
                            expire_on_commit=False,
                        ) as session,
                        session.begin(),
                    ):
                        # Execute outside `lock`: SQL fires _before_cursor,
                        # which acquires the same non-reentrant lock here.
                        loser_isolation = str(
                            session.execute(
                                text("SELECT @@transaction_isolation")
                            ).scalar_one()
                        ).strip().upper()
                        with lock:
                            isolation["loser"] = loser_isolation
                        loser_tx = session.get_transaction()
                        assert loser_tx is not None
                        identity = AnalysisPersistenceService(
                            session, session_factory=_spy_factory
                        ).persist_terminal_result(_result(), job_id=job_id)
                        # The caller-owned transaction must still be active and
                        # identical after conflict recovery.
                        loser_observations["in_transaction_after_recovery"] = (
                            session.in_transaction()
                        )
                        loser_observations["same_transaction_after_recovery"] = (
                            session.get_transaction() is loser_tx
                        )
                        assert session.in_transaction()
                        assert session.get_transaction() is loser_tx
                    failed = False
                    return identity
                finally:
                    _restore_mdl_wait(
                        connection,
                        original_lock_wait_timeout,
                        suppress_error=failed,
                    )
        except BaseException as exc:
            state.fail(exc)
            raise

    def _run_winner():
        with lock:
            thread_ids["winner"] = threading.get_ident()
        try:
            with mysql_engine.connect() as connection:
                original_lock_wait_timeout = _bound_mdl_wait(connection)
                failed = True
                try:
                    with (
                        Session(
                            bind=connection,
                            autoflush=False,
                            expire_on_commit=False,
                        ) as session,
                        session.begin(),
                    ):
                        winner_isolation = str(
                            session.execute(
                                text("SELECT @@transaction_isolation")
                            ).scalar_one()
                        ).strip().upper()
                        with lock:
                            isolation["winner"] = winner_isolation
                        winner_tx = session.get_transaction()
                        assert winner_tx is not None
                        identity = AnalysisPersistenceService(
                            session, session_factory=mysql_factory
                        ).persist_terminal_result(_result(), job_id=job_id)
                        assert session.in_transaction()
                        assert session.get_transaction() is winner_tx
                    state.signal("winner_committed")
                    failed = False
                    return identity
                finally:
                    _restore_mdl_wait(
                        connection,
                        original_lock_wait_timeout,
                        suppress_error=failed,
                    )
        except BaseException as exc:
            state.fail(exc)
            raise

    futures: list[Future[object]] = []
    registered: list[tuple[object, str, object]] = []
    faulthandler.dump_traceback_later(15, exit=False)
    try:
        event.listen(mysql_engine, "before_cursor_execute", _before_cursor)
        registered.append((mysql_engine, "before_cursor_execute", _before_cursor))
        event.listen(mysql_engine, "after_cursor_execute", _after_cursor)
        registered.append((mysql_engine, "after_cursor_execute", _after_cursor))
        event.listen(mysql_engine, "handle_error", _handle_error)
        registered.append((mysql_engine, "handle_error", _handle_error))
        event.listen(Session, "do_orm_execute", _orm_execute)
        registered.append((Session, "do_orm_execute", _orm_execute))

        with ThreadPoolExecutor(max_workers=2) as pool:
            loser_future = pool.submit(_run_loser)
            futures.append(loser_future)
            ordered = state.barrier("loser_lookup_missed") and state.barrier(
                "loser_about_to_insert"
            )
            if ordered:
                winner_future = pool.submit(_run_winner)
                futures.append(winner_future)
                ordered = (
                    state.barrier("winner_lookup_missed")
                    and state.barrier("winner_inserted_run")
                    and state.barrier("winner_committed")
                )
            if ordered:
                state.signal("allow_loser_insert")

            # Always collect every submitted future and preserve the first error.
            for future in futures:
                try:
                    future.result(timeout=TASK_TIMEOUT_SECONDS)
                except BaseException as exc:  # noqa: BLE001 - re-raised below
                    state.fail(exc)

        if state.failure is not None:
            raise state.failure
        assert mysql_engine.pool.checkedout() == 0

        winner_identity = winner_future.result()
        loser_identity = loser_future.result()
    finally:
        faulthandler.cancel_dump_traceback_later()
        state.abort_wakeup()
        for target, identifier, listener in registered:
            event.remove(target, identifier, listener)

    assert isolation == {"winner": "REPEATABLE-READ", "loser": "READ-COMMITTED"}
    assert lookups_seen == {"winner": 1, "loser": 2}
    # Exactly one real DB error: InnoDB ER_DUP_ENTRY on the job_id unique index.
    assert len(db_errors) == 1
    assert db_errors[0][0] == "loser"
    assert db_errors[0][1] == 1062
    assert "uq_analysis_runs_job_id" in db_errors[0][2]

    loser_sql = statements["loser"]
    savepoint_idx = next(
        i for i, sql in enumerate(loser_sql) if sql.upper().startswith("SAVEPOINT")
    )
    insert_idx = next(
        i
        for i, sql in enumerate(loser_sql)
        if sql.upper().startswith("INSERT INTO ANALYSIS_RUNS")
    )
    rollback_idx = next(
        i
        for i, sql in enumerate(loser_sql)
        if sql.upper().startswith("ROLLBACK TO SAVEPOINT")
    )
    recovery_idx = next(
        i
        for i in range(rollback_idx + 1, len(loser_sql))
        if loser_sql[i].upper().startswith("SELECT")
        and "FROM ANALYSIS_RUNS" in loser_sql[i].upper()
        and "FOR UPDATE" in loser_sql[i].upper()
    )
    assert savepoint_idx < insert_idx < rollback_idx < recovery_idx
    assert len(recovery_execution_options) == 1
    assert recovery_execution_options[0].get("populate_existing") is True
    assert factory_calls == 0
    assert loser_observations == {
        "in_transaction_after_recovery": True,
        "same_transaction_after_recovery": True,
    }

    winner_sql = statements["winner"]
    assert any(
        sql.upper().startswith("INSERT INTO ANALYSIS_RUNS") for sql in winner_sql
    )
    assert any(sql.upper().startswith("INSERT INTO FINDINGS") for sql in winner_sql)
    assert finding_rows_submitted["winner"] == 2

    assert loser_identity == winner_identity
    assert loser_identity.job_id == job_id
    assert loser_identity.repository_id == REPO_ID
    assert loser_identity.commit_sha == COMMIT_SHA
    assert loser_identity.status == ANALYSIS_STATUS_SUCCEEDED

    jobs, runs, findings = _rows(mysql_factory)
    assert len(jobs) == 1
    assert len(runs) == 1
    assert runs[0].id == winner_identity.id
    assert runs[0].job_id == job_id
    assert runs[0].repository_id == REPO_ID
    assert runs[0].commit_sha == COMMIT_SHA
    assert runs[0].status == ANALYSIS_STATUS_SUCCEEDED
    assert len(findings) == 2
    assert len({finding.id for finding in findings}) == 2
    assert {finding.analysis_id for finding in findings} == {winner_identity.id}
    assert {finding.status for finding in findings} == {FINDING_STATUS_OPEN}
