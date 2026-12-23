"""Opt-in real MySQL integration tests for execution-timeout fencing.

These tests exercise the timeout failure contract and late-handler fencing
against an isolated ``codevanta_enqueue_test_*`` scratch database. They never
fall back to the application database, never print the configured URL, and skip
explicitly when ``CODEVANTA_TEST_MYSQL_URL`` is not set.
"""

from __future__ import annotations

import threading
from datetime import datetime, timedelta

import pytest
from app.core.config import Settings
from app.core.job_lifecycle import (
    JOB_KIND_EXECUTABLE,
    JOB_STATUS_EXHAUSTED,
    JOB_STATUS_FAILED,
    JOB_STATUS_RUNNING,
)
from app.models.job import Job
from app.worker.completion_service import complete_executable_job
from app.worker.contracts import (
    ClaimedJob,
    JobExecutionContext,
    JobExecutionResult,
    JobOutcome,
)
from app.worker.errors import LeaseLostError, RetryableJobError
from app.worker.failure_service import fail_executable_job
from app.worker.lease import validate_completion_request
from app.worker.timeout import (
    EXECUTION_TIMEOUT_ERROR_CODE,
    EXECUTION_TIMEOUT_ERROR_MESSAGE,
    build_timeout_failure_request,
    run_handler_with_timeout,
)
from sqlalchemy import select
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session, sessionmaker
from tests.mysql_test_support import (
    create_scratch_engine,
    mysql_scratch_url,
    reset_scratch_database,
)

TIMEOUT_DB_PREFIX = "codevanta_enqueue_test_"
NOW = datetime(2026, 1, 1, 12, 0, 0)
LEASE_EXPIRY = NOW + timedelta(seconds=300)
REPO_ID = "22222222-2222-4222-8222-222222222222"
USER_ID = "55555555-5555-4555-8555-555555555555"
COMMIT_SHA = "a" * 40
JOB_ID = "10000000-0000-4000-8000-000000000001"
LEASE_TOKEN = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
UPPERCASE_TOKEN = LEASE_TOKEN.upper()
EVENT_TIMEOUT_SECONDS = 30.0


@pytest.fixture
def mysql_engine():
    url = mysql_scratch_url(allowed_prefixes=(TIMEOUT_DB_PREFIX,))
    engine = create_scratch_engine(
        url,
        pool_size=3,
        max_overflow=0,
        pool_pre_ping=True,
        pool_recycle=1800,
    )
    try:
        reset_scratch_database(engine)
        Job.__table__.create(engine)
        yield engine
    finally:
        engine.dispose()


def _session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )


def _settings() -> Settings:
    return Settings(
        DATABASE_URL="mysql+pymysql://test_user:test_pass@localhost:3306/test_codevanta"
    )


def _context(*, lease_token: str = LEASE_TOKEN) -> JobExecutionContext:
    claimed = ClaimedJob(
        job_id=JOB_ID,
        job_type="analysis_run",
        payload={
            "repository_id": REPO_ID,
            "user_id": USER_ID,
            "commit_sha": COMMIT_SHA,
        },
        attempts=1,
        max_attempts=3,
        lease_token=lease_token,
        lease_expires_at=LEASE_EXPIRY,
    )
    return JobExecutionContext(
        job=claimed,
        worker_id="mysql-timeout-worker",
        settings=_settings(),
        clock=lambda: NOW,
        session_factory=_forbidden_session_factory,  # type: ignore[arg-type]
    )


def _forbidden_session_factory() -> None:
    raise AssertionError("the timeout wrapper must not open a session")


def _make_job(
    *,
    job_id: str = JOB_ID,
    lease_token: str = LEASE_TOKEN,
    attempts: int = 1,
    max_attempts: int = 3,
) -> Job:
    return Job(
        id=job_id,
        job_kind=JOB_KIND_EXECUTABLE,
        job_type="analysis_run",
        payload={"repository_id": REPO_ID, "commit_sha": COMMIT_SHA},
        status=JOB_STATUS_RUNNING,
        attempts=attempts,
        max_attempts=max_attempts,
        available_at=NOW,
        lease_token=lease_token,
        lease_expires_at=LEASE_EXPIRY,
        started_at=NOW,
        worker_heartbeat_at=NOW,
        idempotency_key=f"timeout-mysql-{job_id}",
    )


def _seed_job(engine: Engine, job: Job) -> None:
    with _session_factory(engine)() as session:
        session.add(job)
        session.commit()


def _row_state(
    executor: Session | Connection, job_id: str = JOB_ID
) -> dict[str, object] | None:
    table = Job.__table__
    row = executor.execute(
        select(
            table.c.status,
            table.c.attempts,
            table.c.max_attempts,
            table.c.lease_token,
            table.c.lease_expires_at,
            table.c.worker_heartbeat_at,
            table.c.last_error,
            table.c.error_code,
        ).where(table.c.id == job_id)
    ).one_or_none()
    return dict(row._mapping) if row is not None else None


def _fresh_row_state(engine: Engine, job_id: str = JOB_ID) -> dict[str, object] | None:
    with engine.connect() as connection:
        state = _row_state(connection, job_id)
        connection.rollback()
    return state


class _BlockingHandler:
    job_type = "analysis_run"

    def __init__(self, *, release: threading.Event, started: threading.Event) -> None:
        self.release = release
        self.started = started
        self.thread: threading.Thread | None = None

    def run(self, context: JobExecutionContext) -> JobExecutionResult:
        self.thread = threading.current_thread()
        self.started.set()
        if not self.release.wait(timeout=EVENT_TIMEOUT_SECONDS):
            raise AssertionError("blocked handler was never released by the test")
        return JobExecutionResult(outcome=JobOutcome.SUCCEEDED)


def test_timeout_mysql_failure_fences_late_handler_completion(
    mysql_engine: Engine,
) -> None:
    _seed_job(mysql_engine, _make_job())
    before = _fresh_row_state(mysql_engine)
    assert before is not None

    release = threading.Event()
    started = threading.Event()
    handler = _BlockingHandler(release=release, started=started)
    context = _context()
    monotonic=lambda: 0.0
    try:
        with pytest.raises(RetryableJobError) as caught:
            run_handler_with_timeout(
                handler,
                context,
                timeout_seconds=0.02,
                monotonic=lambda: 0.0,
            )
    finally:
        release.set()

    assert caught.value.code == EXECUTION_TIMEOUT_ERROR_CODE
    assert caught.value.message == EXECUTION_TIMEOUT_ERROR_MESSAGE
    assert started.is_set()
    assert handler.thread is not None and handler.thread.daemon is True

    request = build_timeout_failure_request(context, now=NOW)
    with _session_factory(mysql_engine)() as session:
        status = fail_executable_job(session, request)
        in_transaction = _row_state(session)
        assert in_transaction is not None
        assert in_transaction["status"] == JOB_STATUS_FAILED
        session.commit()

    assert status == JOB_STATUS_FAILED
    after_failure = _fresh_row_state(mysql_engine)
    assert after_failure is not None
    assert after_failure["status"] == JOB_STATUS_FAILED
    assert after_failure["error_code"] == EXECUTION_TIMEOUT_ERROR_CODE
    assert after_failure["last_error"] == EXECUTION_TIMEOUT_ERROR_MESSAGE
    assert after_failure["lease_token"] is None
    assert after_failure["lease_expires_at"] is None
    assert after_failure["worker_heartbeat_at"] is None
    assert after_failure["attempts"] == before["attempts"]
    assert after_failure["max_attempts"] == before["max_attempts"]

    # The abandoned handler's late completion attempt must lose to the fenced
    # timeout failure and must not change the persisted terminal status.
    errors: list[BaseException] = []
    done = threading.Event()

    def _late_completion() -> None:
        try:
            with _session_factory(mysql_engine)() as session:
                completion = validate_completion_request(
                    job_id=JOB_ID,
                    job_type="analysis_run",
                    lease_token=LEASE_TOKEN,
                    now=NOW,
                )
                complete_executable_job(session, completion)
                session.commit()
        except BaseException as exc:  # noqa: BLE001 - orphan thread reports its outcome
            errors.append(exc)
        finally:
            done.set()

    orphan = threading.Thread(target=_late_completion, daemon=True)
    orphan.start()
    assert done.wait(timeout=EVENT_TIMEOUT_SECONDS)
    if not orphan.is_alive():
        orphan.join(timeout=EVENT_TIMEOUT_SECONDS)

    assert len(errors) == 1
    assert isinstance(errors[0], LeaseLostError)
    assert _fresh_row_state(mysql_engine) == after_failure


def test_timeout_mysql_exact_token_comparison_rejects_case_variant(
    mysql_engine: Engine,
) -> None:
    _seed_job(mysql_engine, _make_job(lease_token=UPPERCASE_TOKEN))
    before = _fresh_row_state(mysql_engine)

    request = build_timeout_failure_request(_context(), now=NOW)
    with _session_factory(mysql_engine)() as session:
        with pytest.raises(LeaseLostError):
            fail_executable_job(session, request)
        session.rollback()

    after = _fresh_row_state(mysql_engine)
    assert before is not None and after is not None
    assert after == before
    assert after["status"] == JOB_STATUS_RUNNING
    assert after["lease_token"] == UPPERCASE_TOKEN
    assert after["error_code"] is None


def test_timeout_mysql_failure_exhausts_last_attempt(mysql_engine: Engine) -> None:
    _seed_job(mysql_engine, _make_job(attempts=3, max_attempts=3))
    request = build_timeout_failure_request(_context(), now=NOW)

    with _session_factory(mysql_engine)() as session:
        status = fail_executable_job(session, request)
        in_transaction = _row_state(session)
        assert in_transaction is not None
        assert in_transaction["status"] == JOB_STATUS_EXHAUSTED
        session.commit()

    assert status == JOB_STATUS_EXHAUSTED
    after = _fresh_row_state(mysql_engine)
    assert after is not None
    assert after["status"] == JOB_STATUS_EXHAUSTED
    assert after["error_code"] == EXECUTION_TIMEOUT_ERROR_CODE
    assert after["lease_token"] is None
    assert after["lease_expires_at"] is None
