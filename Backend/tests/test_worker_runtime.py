"""Focused tests for the minimal worker runtime.

These tests use in-memory SQLite only. They never contact MySQL or the
application database.
"""

from __future__ import annotations

import signal
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.core.job_lifecycle import (
    JOB_KIND_EXECUTABLE,
    JOB_KIND_MARKER,
    JOB_STATUS_COMPLETED,
    JOB_STATUS_EXHAUSTED,
    JOB_STATUS_FAILED,
    JOB_STATUS_QUEUED,
    JOB_STATUS_RUNNING,
    JOB_STATUS_SUCCEEDED,
    MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY,
)
from app.models.job import Job
from app.worker import runtime as runtime_module
from app.worker.contracts import (
    JobExecutionContext,
    JobExecutionResult,
    JobFailureClass,
    JobOutcome,
)
from app.worker.errors import LeaseLostError, RetryableJobError, TerminalJobError
from app.worker.registry import HandlerRegistry
from app.worker.runtime import WorkerRuntime, _install_signal_handlers, run_worker
from app.worker.shutdown import ShutdownCoordinator

NOW = datetime(2026, 1, 1, 12, 0, 0)
REPO_ID = "22222222-2222-4222-8222-222222222222"
USER_ID = "55555555-5555-4555-8555-555555555555"
COMMIT_SHA = "a" * 40
JOB_ID = "10000000-0000-4000-8000-000000000001"
SECOND_JOB_ID = "10000000-0000-4000-8000-000000000002"
THIRD_JOB_ID = "10000000-0000-4000-8000-000000000003"
TEST_DB_URL = "mysql+pymysql://test_user:test_pass@localhost:3306/test_codevanta"


class _Handler:
    def __init__(
        self,
        job_type: str,
        run_fn: Callable[[JobExecutionContext], JobExecutionResult],
    ) -> None:
        self.job_type = job_type
        self._run_fn = run_fn

    def run(self, context: JobExecutionContext) -> JobExecutionResult:
        return self._run_fn(context)


def _settings(**overrides: object) -> Settings:
    params: dict[str, object] = {
        "DATABASE_URL": TEST_DB_URL,
        "WORKER_POLL_INTERVAL_SECONDS": 1,
        "WORKER_LEASE_SECONDS": 60,
        "WORKER_SHUTDOWN_GRACE_SECONDS": 5,
        "WORKER_ID": "runtime-test-worker",
        # These short grace/lease test windows require proportionally tighter
        # driver timeouts than the production defaults.
        "WORKER_DB_POOL_TIMEOUT_SECONDS": 1,
        "WORKER_HEARTBEAT_CONNECT_TIMEOUT_SECONDS": 0.2,
        "WORKER_HEARTBEAT_READ_TIMEOUT_SECONDS": 0.2,
        "WORKER_HEARTBEAT_WRITE_TIMEOUT_SECONDS": 0.2,
        "WORKER_HEARTBEAT_POOL_TIMEOUT_SECONDS": 0.1,
    }
    params.update(overrides)
    return Settings(**params)


@pytest.fixture
def engine():
    db_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Job.__table__.create(db_engine)
    try:
        yield db_engine
    finally:
        db_engine.dispose()


@pytest.fixture
def session_factory(engine):
    return sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )


def _seed_job(
    session_factory,
    *,
    job_id: str = JOB_ID,
    job_type: str = "analysis_run",
    max_attempts: int = 3,
    status: str = JOB_STATUS_QUEUED,
    available_at: datetime = NOW - timedelta(seconds=10),
) -> None:
    payload = {"repository_id": REPO_ID, "user_id": USER_ID}
    if job_type == "analysis_run":
        payload["commit_sha"] = COMMIT_SHA
    with session_factory() as session, session.begin():
        session.add(
            Job(
                id=job_id,
                job_kind=JOB_KIND_EXECUTABLE,
                job_type=job_type,
                payload=payload,
                status=status,
                attempts=0,
                max_attempts=max_attempts,
                available_at=available_at,
                idempotency_key=f"runtime-test-{job_id}",
            )
        )


def _row_state(engine, job_id: str = JOB_ID) -> dict[str, object]:
    with engine.connect() as connection:
        row = connection.execute(
            select(
                Job.__table__.c.status,
                Job.__table__.c.attempts,
                Job.__table__.c.error_code,
                Job.__table__.c.last_error,
                Job.__table__.c.lease_token,
                Job.__table__.c.lease_expires_at,
                Job.__table__.c.completed_at,
            ).where(Job.__table__.c.id == job_id)
        ).one()
        return dict(row._mapping)


def _collect_events():
    events: list[dict[str, object]] = []

    def _log(**kwargs: object) -> None:
        events.append(kwargs)

    return events, _log


def _runtime(
    *,
    settings: Settings,
    registry: HandlerRegistry,
    session_factory,
    event_logger: Callable[..., None],
    monotonic: Callable[[], float] | None = None,
    shutdown: ShutdownCoordinator | None = None,
    timeout_seconds: float | None = None,
    stop_check: Callable[[], bool] | None = None,
    clock: Callable[[], datetime] | None = None,
    heartbeat_interval_seconds: float | None = None,
    heartbeat_session_factory: Callable[[], Session] | None = None,
) -> WorkerRuntime:
    kwargs: dict[str, object] = {
        "settings": settings,
        "registry": registry,
        "session_factory": session_factory,
        "heartbeat_session_factory": heartbeat_session_factory,
        "event_logger": event_logger,
        "shutdown": shutdown,
        "stop_check": stop_check,
    }
    if monotonic is not None:
        kwargs["monotonic"] = monotonic
    if clock is not None:
        kwargs["clock"] = clock
    runtime = WorkerRuntime(**kwargs)
    if timeout_seconds is not None:
        runtime._timeout_seconds = timeout_seconds
    if heartbeat_interval_seconds is not None:
        runtime._heartbeat_interval_seconds = heartbeat_interval_seconds
    return runtime


def test_empty_discovery_polls_and_shuts_down_cleanly(session_factory, engine) -> None:
    events, log = _collect_events()
    sleeps: list[float] = []
    runtime = _runtime(
        settings=_settings(WORKER_POLL_INTERVAL_SECONDS=1),
        registry=HandlerRegistry([_Handler("analysis_run", lambda ctx: None)]),  # type: ignore[list-item]
        session_factory=session_factory,
        event_logger=log,
        monotonic=lambda: len(sleeps) * 0.5,
        stop_check=lambda: len(sleeps) >= 4,
    )
    runtime._sleep = sleeps.append  # type: ignore[method-assign]

    runtime.run()

    assert sum(e["event"] == "worker.poll_empty" for e in events) == 2
    assert events[-1]["event"] == "worker.shutdown"
    assert events[-1]["outcome"] == "shutdown"
    assert sleeps == [0.1, 0.1, 0.1, 0.1]
    with engine.connect() as connection:
        assert connection.execute(select(Job.__table__.c.id)).all() == []


def test_successful_claim_and_execution_commits_before_handler(
    session_factory, engine
) -> None:
    _seed_job(session_factory)
    events, log = _collect_events()
    active_sessions: list[Session] = []
    seen_results: list[JobExecutionResult] = []
    runtime_holder: list[WorkerRuntime] = []

    def _run(context: JobExecutionContext) -> JobExecutionResult:
        assert len(active_sessions) == 0
        assert context.job.attempts == 1
        assert context.job.lease_token
        result = JobExecutionResult(outcome=JobOutcome.SUCCEEDED)
        seen_results.append(result)
        runtime_holder[0].request_shutdown()
        return result

    def _tracked_factory() -> Session:
        session = session_factory()
        active_sessions.append(session)
        original_close = session.close

        def _close() -> None:
            active_sessions.remove(session)
            original_close()

        session.close = _close  # type: ignore[method-assign]
        return session

    runtime = _runtime(
        settings=_settings(),
        registry=HandlerRegistry([_Handler("analysis_run", _run)]),
        session_factory=_tracked_factory,
        event_logger=log,
    )
    runtime_holder.append(runtime)

    runtime.run()

    state = _row_state(engine)
    assert state["status"] == JOB_STATUS_SUCCEEDED
    assert state["attempts"] == 1
    assert state["lease_token"] is None
    assert state["lease_expires_at"] is None
    assert state["completed_at"] is not None
    assert len(seen_results) == 1
    outcomes = [e.get("outcome") for e in events]
    assert "started" in outcomes
    assert "succeeded" in outcomes
    assert events[-1]["event"] == "worker.shutdown"


def test_handler_timeout_persists_retryable_failure(session_factory, engine) -> None:
    _seed_job(session_factory)
    events, log = _collect_events()
    release = threading.Event()
    runtime_holder: list[WorkerRuntime] = []

    def _stop_on_timeout(**kwargs: object) -> None:
        log(**kwargs)
        if kwargs.get("outcome") == "timed_out":
            runtime_holder[0].request_shutdown()

    def _blocked(_context: JobExecutionContext) -> JobExecutionResult:
        release.wait(timeout=2)
        return JobExecutionResult(outcome=JobOutcome.SUCCEEDED)

    runtime = _runtime(
        settings=_settings(),
        registry=HandlerRegistry([_Handler("analysis_run", _blocked)]),
        session_factory=session_factory,
        event_logger=_stop_on_timeout,
        timeout_seconds=0.05,
    )
    runtime_holder.append(runtime)

    try:
        runtime.run()
    finally:
        release.set()

    state = _row_state(engine)
    assert state["status"] == JOB_STATUS_FAILED
    assert state["attempts"] == 1
    assert state["error_code"] == "execution_timeout"
    assert state["lease_token"] is None
    assert any(e.get("outcome") == "timed_out" for e in events)
    assert any(e["event"] == "job.abandoned" for e in events)


@pytest.mark.parametrize(
    ("max_attempts", "failure", "expected_status", "expected_outcome"),
    [
        (3, JobFailureClass.RETRYABLE, JOB_STATUS_FAILED, "failed"),
        (1, JobFailureClass.RETRYABLE, JOB_STATUS_EXHAUSTED, "exhausted"),
        (3, JobFailureClass.TERMINAL, JOB_STATUS_EXHAUSTED, "exhausted"),
    ],
)
def test_retry_and_exhausted_outcomes(
    session_factory,
    engine,
    max_attempts: int,
    failure: JobFailureClass,
    expected_status: str,
    expected_outcome: str,
) -> None:
    _seed_job(session_factory, max_attempts=max_attempts)
    events, log = _collect_events()
    runtime_holder: list[WorkerRuntime] = []

    def _fail(_context: JobExecutionContext) -> JobExecutionResult:
        runtime_holder[0].request_shutdown()
        return JobExecutionResult(
            outcome=JobOutcome.FAILED,
            failure_class=failure,
            error_code="upstream_error",
            error_message="Upstream request failed",
        )

    runtime = _runtime(
        settings=_settings(),
        registry=HandlerRegistry([_Handler("analysis_run", _fail)]),
        session_factory=session_factory,
        event_logger=log,
    )
    runtime_holder.append(runtime)

    runtime.run()

    state = _row_state(engine)
    assert state["status"] == expected_status
    assert state["error_code"] == "upstream_error"
    assert state["lease_token"] is None
    assert any(e.get("outcome") == expected_outcome for e in events)


def test_lease_lost_outcome_is_logged_and_does_not_overwrite_row(
    session_factory,
    engine,
) -> None:
    _seed_job(session_factory)
    events, log = _collect_events()
    runtime_holder: list[WorkerRuntime] = []

    def _steal_lease(_context: JobExecutionContext) -> JobExecutionResult:
        with session_factory() as session, session.begin():
            session.execute(
                Job.__table__.update()
                .where(Job.__table__.c.id == JOB_ID)
                .values(
                    lease_token="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
                    last_error="Reaper takeover",
                )
            )
        runtime_holder[0].request_shutdown()
        return JobExecutionResult(outcome=JobOutcome.SUCCEEDED)

    runtime = _runtime(
        settings=_settings(),
        registry=HandlerRegistry([_Handler("analysis_run", _steal_lease)]),
        session_factory=session_factory,
        event_logger=log,
    )
    runtime_holder.append(runtime)

    runtime.run()

    state = _row_state(engine)
    assert state["status"] == "running"
    assert state["lease_token"] == "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    assert state["last_error"] == "Reaper takeover"
    assert any(e.get("outcome") == "lease_lost" for e in events)
    assert not any(e.get("outcome") == "succeeded" for e in events)


def test_single_cycle_claims_at_most_one_job(session_factory, engine) -> None:
    for job_id in (JOB_ID, SECOND_JOB_ID, THIRD_JOB_ID):
        _seed_job(session_factory, job_id=job_id)
    events, log = _collect_events()
    runtime_holder: list[WorkerRuntime] = []

    def _stop_on_first_start(**kwargs: object) -> None:
        log(**kwargs)
        if kwargs.get("event") == "job.started":
            runtime_holder[0].request_shutdown()

    runtime = _runtime(
        settings=_settings(),
        registry=HandlerRegistry(
            [
                _Handler(
                    "analysis_run",
                    lambda ctx: JobExecutionResult(outcome=JobOutcome.SUCCEEDED),
                )
            ]
        ),
        session_factory=session_factory,
        event_logger=_stop_on_first_start,
        clock=lambda: NOW,
    )
    runtime_holder.append(runtime)

    assert runtime._claim_limit == 1
    with pytest.raises(ValueError, match="claim_limit"):
        WorkerRuntime(
            settings=_settings(),
            registry=HandlerRegistry([_Handler("analysis_run", lambda ctx: None)]),  # type: ignore[list-item]
            session_factory=session_factory,
            claim_limit=2,
        )

    runtime.run()

    assert sum(e["event"] == "job.started" for e in events) == 1
    assert sum(e.get("outcome") == "succeeded" for e in events) == 1
    assert _row_state(engine, JOB_ID)["status"] == JOB_STATUS_SUCCEEDED
    for remaining_id in (SECOND_JOB_ID, THIRD_JOB_ID):
        state = _row_state(engine, remaining_id)
        assert state["status"] == JOB_STATUS_QUEUED
        assert state["attempts"] == 0
        assert state["lease_token"] is None


def test_concurrent_shutdown_drains_active_handler_within_grace(
    session_factory, engine
) -> None:
    _seed_job(session_factory)
    events, log = _collect_events()
    handler_entered = threading.Event()
    shutdown_requested = threading.Event()
    release_handler = threading.Event()

    class _ObservingShutdown(ShutdownCoordinator):
        def request_shutdown(self) -> bool:
            shutdown_requested.set()
            return super().request_shutdown()

    shutdown = _ObservingShutdown()

    def _run(_context: JobExecutionContext) -> JobExecutionResult:
        handler_entered.set()
        assert shutdown_requested.wait(timeout=5)
        assert release_handler.wait(timeout=5)
        return JobExecutionResult(outcome=JobOutcome.SUCCEEDED)

    runtime = _runtime(
        settings=_settings(WORKER_SHUTDOWN_GRACE_SECONDS=5),
        registry=HandlerRegistry([_Handler("analysis_run", _run)]),
        session_factory=session_factory,
        event_logger=log,
        shutdown=shutdown,
        clock=lambda: NOW,
    )
    worker_thread = threading.Thread(target=runtime.run, daemon=True)
    drained: list[bool] = []
    shutdown_thread = threading.Thread(
        target=lambda: drained.append(runtime.wait_for_shutdown()), daemon=True
    )

    try:
        worker_thread.start()
        assert handler_entered.wait(timeout=5)
        shutdown_thread.start()
        assert shutdown_requested.wait(timeout=5)
        assert not drained
        assert _row_state(engine)["status"] == "running"
        release_handler.set()
        shutdown_thread.join(timeout=5)
        worker_thread.join(timeout=5)
    finally:
        release_handler.set()

    assert not shutdown_thread.is_alive()
    assert not worker_thread.is_alive()
    assert drained == [True]
    assert _row_state(engine)["status"] == JOB_STATUS_SUCCEEDED
    assert _row_state(engine)["lease_token"] is None
    assert sum(e["event"] == "job.started" for e in events) == 1
    assert sum(e.get("outcome") == "succeeded" for e in events) == 1
    assert events[-1]["event"] == "worker.shutdown"
    assert events[-1]["outcome"] == "shutdown"


def test_concurrent_shutdown_grace_expiry_does_not_block_indefinitely(
    session_factory, engine
) -> None:
    _seed_job(session_factory)
    events, log = _collect_events()
    handler_entered = threading.Event()
    release_handler = threading.Event()

    def _run(_context: JobExecutionContext) -> JobExecutionResult:
        handler_entered.set()
        assert release_handler.wait(timeout=5)
        return JobExecutionResult(outcome=JobOutcome.SUCCEEDED)

    runtime = _runtime(
        settings=_settings(WORKER_SHUTDOWN_GRACE_SECONDS=0),
        registry=HandlerRegistry([_Handler("analysis_run", _run)]),
        session_factory=session_factory,
        event_logger=log,
        clock=lambda: NOW,
    )
    worker_thread = threading.Thread(target=runtime.run, daemon=True)

    try:
        worker_thread.start()
        assert handler_entered.wait(timeout=5)
        started = time.monotonic()
        drained = runtime.wait_for_shutdown()
        elapsed = time.monotonic() - started
        assert drained is False
        assert elapsed < 1
        assert not any(e.get("outcome") == "succeeded" for e in events)
        state = _row_state(engine)
        assert state["status"] == "running"
        assert state["lease_token"] is not None
        release_handler.set()
        worker_thread.join(timeout=5)
    finally:
        release_handler.set()

    assert not worker_thread.is_alive()
    assert _row_state(engine)["status"] == JOB_STATUS_SUCCEEDED
    assert sum(e["event"] == "job.started" for e in events) == 1
    assert sum(e.get("outcome") == "succeeded" for e in events) == 1


def test_shutdown_during_handler_prevents_subsequent_claims(
    session_factory, engine
) -> None:
    for job_id in (JOB_ID, SECOND_JOB_ID):
        _seed_job(session_factory, job_id=job_id)
    events, log = _collect_events()
    first_entered = threading.Event()
    release_handler = threading.Event()

    def _run(_context: JobExecutionContext) -> JobExecutionResult:
        first_entered.set()
        assert release_handler.wait(timeout=5)
        return JobExecutionResult(outcome=JobOutcome.SUCCEEDED)

    runtime = _runtime(
        settings=_settings(),
        registry=HandlerRegistry([_Handler("analysis_run", _run)]),
        session_factory=session_factory,
        event_logger=log,
        clock=lambda: NOW,
    )
    worker_thread = threading.Thread(target=runtime.run, daemon=True)

    try:
        worker_thread.start()
        assert first_entered.wait(timeout=5)
        runtime.request_shutdown()
        release_handler.set()
        worker_thread.join(timeout=5)
    finally:
        release_handler.set()

    assert not worker_thread.is_alive()
    assert sum(e["event"] == "job.started" for e in events) == 1
    assert _row_state(engine, JOB_ID)["status"] == JOB_STATUS_SUCCEEDED
    second_state = _row_state(engine, SECOND_JOB_ID)
    assert second_state["status"] == JOB_STATUS_QUEUED
    assert second_state["attempts"] == 0
    assert second_state["lease_token"] is None


def test_shutdown_during_claim_rolls_back_claim(session_factory, engine) -> None:
    _seed_job(session_factory)
    events, log = _collect_events()
    stop_calls: list[bool] = []

    def _stop_check() -> bool:
        # False for run() loop and the pre-claim check; True right after claim.
        stop_calls.append(True)
        return len(stop_calls) >= 3

    runtime = _runtime(
        settings=_settings(),
        registry=HandlerRegistry(
            [
                _Handler(
                    "analysis_run",
                    lambda ctx: JobExecutionResult(outcome=JobOutcome.SUCCEEDED),
                )
            ]
        ),
        session_factory=session_factory,
        event_logger=log,
        clock=lambda: NOW,
        stop_check=_stop_check,
    )
    runtime.run()

    state = _row_state(engine)
    assert state["status"] == JOB_STATUS_QUEUED
    assert state["attempts"] == 0
    assert state["lease_token"] is None
    assert not any(e["event"] == "job.started" for e in events)
    assert events[-1]["event"] == "worker.shutdown"


def test_shutdown_before_admission_prevents_claims(session_factory, engine) -> None:
    _seed_job(session_factory)
    events, log = _collect_events()
    shutdown = ShutdownCoordinator()
    shutdown.request_shutdown()

    runtime = _runtime(
        settings=_settings(),
        registry=HandlerRegistry([_Handler("analysis_run", lambda ctx: None)]),  # type: ignore[list-item]
        session_factory=session_factory,
        event_logger=log,
        shutdown=shutdown,
    )
    runtime.run()

    assert _row_state(engine)["status"] == JOB_STATUS_QUEUED
    assert not any(e["event"] == "job.started" for e in events)
    assert events[-1]["event"] == "worker.shutdown"


def test_unexpected_handler_exception_persists_safe_failure(
    session_factory,
    engine,
) -> None:
    _seed_job(session_factory, max_attempts=3)
    events, log = _collect_events()
    runtime_holder: list[WorkerRuntime] = []
    commits: list[object] = []
    rollbacks: list[object] = []

    event.listen(engine, "commit", lambda conn: commits.append(conn))
    event.listen(engine, "rollback", lambda conn: rollbacks.append(conn))

    def _raise(_context: JobExecutionContext) -> JobExecutionResult:
        runtime_holder[0].request_shutdown()
        raise RuntimeError("secret token ghp_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")

    runtime = _runtime(
        settings=_settings(),
        registry=HandlerRegistry([_Handler("analysis_run", _raise)]),
        session_factory=session_factory,
        event_logger=log,
    )
    runtime_holder.append(runtime)

    runtime.run()

    # Capture transaction events before the read-only assertion query closes.
    commit_count, rollback_count = len(commits), len(rollbacks)
    state = _row_state(engine)
    assert state["status"] == JOB_STATUS_EXHAUSTED
    assert state["error_code"] == "handler_error"
    assert state["last_error"] == "Job execution failed."
    assert "ghp_" not in str(state["last_error"])
    assert commit_count == 3  # recovery scan + claim transaction + terminal persistence
    assert rollback_count == 0
    assert any(e.get("outcome") == "exhausted" for e in events)


def test_typed_worker_errors_classify_retryability(session_factory, engine) -> None:
    _seed_job(session_factory, max_attempts=3)
    events, log = _collect_events()
    runtime_holder: list[WorkerRuntime] = []

    def _retryable(_context: JobExecutionContext) -> JobExecutionResult:
        runtime_holder[0].request_shutdown()
        raise RetryableJobError("Upstream unavailable", code="upstream_unavailable")

    runtime = _runtime(
        settings=_settings(),
        registry=HandlerRegistry([_Handler("analysis_run", _retryable)]),
        session_factory=session_factory,
        event_logger=log,
    )
    runtime_holder.append(runtime)
    runtime.run()

    assert _row_state(engine)["status"] == JOB_STATUS_FAILED
    assert _row_state(engine)["error_code"] == "upstream_unavailable"
    assert any(e.get("outcome") == "failed" for e in events)

    _seed_job(session_factory, job_id=SECOND_JOB_ID)
    events2, log2 = _collect_events()
    runtime_holder2: list[WorkerRuntime] = []

    def _terminal(_context: JobExecutionContext) -> JobExecutionResult:
        runtime_holder2[0].request_shutdown()
        raise TerminalJobError("Invalid payload", code="invalid_payload")

    runtime2 = _runtime(
        settings=_settings(),
        registry=HandlerRegistry([_Handler("analysis_run", _terminal)]),
        session_factory=session_factory,
        event_logger=log2,
    )
    runtime_holder2.append(runtime2)
    runtime2.run()

    assert _row_state(engine, SECOND_JOB_ID)["status"] == JOB_STATUS_EXHAUSTED
    assert _row_state(engine, SECOND_JOB_ID)["error_code"] == "invalid_payload"
    assert any(e.get("outcome") == "exhausted" for e in events2)


def test_lease_seconds_too_short_fails_closed(session_factory) -> None:
    with pytest.raises(ValueError, match="timeout_seconds"):
        WorkerRuntime(
            settings=_settings(
                WORKER_POLL_INTERVAL_SECONDS=0.5,
                WORKER_LEASE_SECONDS=1,
                WORKER_HEARTBEAT_CONNECT_TIMEOUT_SECONDS=0.05,
                WORKER_HEARTBEAT_READ_TIMEOUT_SECONDS=0.05,
                WORKER_HEARTBEAT_WRITE_TIMEOUT_SECONDS=0.05,
                WORKER_HEARTBEAT_POOL_TIMEOUT_SECONDS=0.05,
            ),
            registry=HandlerRegistry([_Handler("analysis_run", lambda ctx: None)]),  # type: ignore[list-item]
            session_factory=session_factory,
        )


def test_signal_handlers_restored_after_normal_and_exceptional_exit(
    session_factory,
) -> None:
    original_sigint = signal.getsignal(signal.SIGINT)
    original_sigterm = signal.getsignal(signal.SIGTERM)
    registry = HandlerRegistry(
        [
            _Handler(
                "analysis_run",
                lambda ctx: JobExecutionResult(outcome=JobOutcome.SUCCEEDED),
            )
        ]
    )
    events, log = _collect_events()
    observed: list[tuple[object, object]] = []

    def _stop_check() -> bool:
        observed.append(
            (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM))
        )
        return True

    run_worker(
        registry=registry,
        settings=_settings(),
        session_factory=session_factory,
        event_logger=log,
        stop_check=_stop_check,
    )

    assert len(observed) == 1
    assert observed[0][0] is not original_sigint
    assert observed[0][1] is not original_sigterm
    assert signal.getsignal(signal.SIGINT) is original_sigint
    assert signal.getsignal(signal.SIGTERM) is original_sigterm
    assert events[-1]["event"] == "worker.shutdown"

    def _broken_clock() -> datetime:
        raise RuntimeError("clock failure")

    with pytest.raises(RuntimeError, match="clock failure"):
        run_worker(
            registry=registry,
            settings=_settings(),
            session_factory=session_factory,
            event_logger=log,
            clock=_broken_clock,
        )

    assert signal.getsignal(signal.SIGINT) is original_sigint
    assert signal.getsignal(signal.SIGTERM) is original_sigterm


def test_signal_handlers_not_registered_from_non_main_thread(
    session_factory,
) -> None:
    original_sigint = signal.getsignal(signal.SIGINT)
    original_sigterm = signal.getsignal(signal.SIGTERM)
    _, log = _collect_events()
    runtime = _runtime(
        settings=_settings(),
        registry=HandlerRegistry(
            [
                _Handler(
                    "analysis_run",
                    lambda ctx: JobExecutionResult(outcome=JobOutcome.SUCCEEDED),
                )
            ]
        ),
        session_factory=session_factory,
        event_logger=log,
        stop_check=lambda: True,
    )
    results: list[object] = []

    def _worker() -> None:
        results.append(_install_signal_handlers(runtime)())

    thread = threading.Thread(target=_worker)
    thread.start()
    thread.join(timeout=5)

    assert not thread.is_alive()
    assert results == [None]
    assert signal.getsignal(signal.SIGINT) is original_sigint
    assert signal.getsignal(signal.SIGTERM) is original_sigterm


class _OperationalFailureFactory:
    """Raise an operational DB error on one chosen session-factory call."""

    def __init__(self, factory: Callable[[], Session], fail_on_call: int) -> None:
        self._factory = factory
        self._fail_on_call = fail_on_call
        self.calls = 0

    def __call__(self) -> Session:
        self.calls += 1
        if self.calls == self._fail_on_call:
            raise OperationalError("SELECT 1", {}, Exception("connection lost"))
        return self._factory()


def test_completion_persistence_operational_error_does_not_claim_success(
    session_factory, engine
) -> None:
    _seed_job(session_factory)
    _seed_job(session_factory, job_id=SECOND_JOB_ID)
    events, log = _collect_events()
    runtime_holder: list[WorkerRuntime] = []

    def _run(context: JobExecutionContext) -> JobExecutionResult:
        if context.job.job_id == SECOND_JOB_ID:
            runtime_holder[0].request_shutdown()
        return JobExecutionResult(outcome=JobOutcome.SUCCEEDED)

    failing_factory = _OperationalFailureFactory(session_factory, fail_on_call=3)
    runtime = _runtime(
        settings=_settings(),
        registry=HandlerRegistry([_Handler("analysis_run", _run)]),
        session_factory=failing_factory,
        event_logger=log,
        clock=lambda: NOW,
    )
    runtime_holder.append(runtime)

    runtime.run()

    persistence_errors = [e for e in events if e["event"] == "job.persistence_error"]
    assert len(persistence_errors) == 1
    assert persistence_errors[0]["job_id"] == JOB_ID
    assert persistence_errors[0]["error_code"] == "persistence_unavailable"
    assert not any(
        e.get("outcome") == "succeeded" and e.get("job_id") == JOB_ID for e in events
    )
    first_state = _row_state(engine, JOB_ID)
    assert first_state["status"] == "running"
    assert first_state["lease_token"] is not None
    assert _row_state(engine, SECOND_JOB_ID)["status"] == JOB_STATUS_SUCCEEDED
    assert events[-1]["event"] == "worker.shutdown"


def test_failure_persistence_operational_error_does_not_retry_stale_lease(
    session_factory, engine
) -> None:
    _seed_job(session_factory)
    events, log = _collect_events()
    runtime_holder: list[WorkerRuntime] = []

    def _run(_context: JobExecutionContext) -> JobExecutionResult:
        runtime_holder[0].request_shutdown()
        return JobExecutionResult(
            outcome=JobOutcome.FAILED,
            failure_class=JobFailureClass.RETRYABLE,
            error_code="upstream_error",
            error_message="Upstream request failed",
        )

    failing_factory = _OperationalFailureFactory(session_factory, fail_on_call=3)
    runtime = _runtime(
        settings=_settings(),
        registry=HandlerRegistry([_Handler("analysis_run", _run)]),
        session_factory=failing_factory,
        event_logger=log,
        clock=lambda: NOW,
    )
    runtime_holder.append(runtime)

    runtime.run()

    assert failing_factory.calls == 3
    assert sum(e["event"] == "job.persistence_error" for e in events) == 1
    assert not any(e.get("outcome") in {"failed", "exhausted"} for e in events)
    state = _row_state(engine)
    assert state["status"] == "running"
    assert state["lease_token"] is not None
    assert events[-1]["event"] == "worker.shutdown"


def test_non_recoverable_persistence_error_propagates(session_factory) -> None:
    _seed_job(session_factory)
    events, log = _collect_events()

    class _ProgrammingErrorFactory:
        def __init__(self) -> None:
            self.calls = 0

        def __call__(self) -> Session:
            self.calls += 1
            if self.calls == 2:
                raise RuntimeError("programming error")
            return session_factory()

    runtime = _runtime(
        settings=_settings(),
        registry=HandlerRegistry(
            [
                _Handler(
                    "analysis_run",
                    lambda ctx: JobExecutionResult(outcome=JobOutcome.SUCCEEDED),
                )
            ]
        ),
        session_factory=_ProgrammingErrorFactory(),
        event_logger=log,
        clock=lambda: NOW,
    )

    with pytest.raises(RuntimeError, match="programming error"):
        runtime.run()

    assert not any(e["event"] == "job.succeeded" for e in events)


# --- Heartbeat renewal and expired-lease recovery wiring ---


def _seed_running_job(
    session_factory,
    *,
    job_id: str = JOB_ID,
    job_type: str = "analysis_run",
    job_kind: str = JOB_KIND_EXECUTABLE,
    status: str = JOB_STATUS_RUNNING,
    attempts: int = 1,
    max_attempts: int = 3,
    lease_token: str | None = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
    lease_expires_at: datetime | None = NOW - timedelta(seconds=1),
    available_at: datetime = NOW - timedelta(seconds=10),
) -> None:
    payload = {"repository_id": REPO_ID, "user_id": USER_ID}
    if job_type == "analysis_run":
        payload["commit_sha"] = COMMIT_SHA
    with session_factory() as session, session.begin():
        session.add(
            Job(
                id=job_id,
                job_kind=job_kind,
                job_type=job_type,
                payload=payload,
                status=status,
                attempts=attempts,
                max_attempts=max_attempts,
                available_at=available_at,
                lease_token=lease_token,
                lease_expires_at=lease_expires_at,
                started_at=NOW - timedelta(seconds=300),
                idempotency_key=f"runtime-running-{job_id}",
            )
        )


def test_heartbeat_renews_in_flight_lease_and_allows_completion(
    session_factory, engine
) -> None:
    _seed_job(session_factory)
    events, log = _collect_events()
    renewed = threading.Event()
    clock_state = {"now": NOW}
    runtime_holder: list[WorkerRuntime] = []

    def _clock() -> datetime:
        return clock_state["now"]

    def _log(**kwargs: object) -> None:
        log(**kwargs)
        if kwargs.get("event") == "job.heartbeat_renewed":
            renewed.set()

    def _run(_context: JobExecutionContext) -> JobExecutionResult:
        try:
            clock_state["now"] = NOW + timedelta(seconds=30)
            assert renewed.wait(timeout=5)
            with session_factory() as session:
                row = session.execute(
                    select(
                        Job.__table__.c.lease_expires_at,
                        Job.__table__.c.worker_heartbeat_at,
                    ).where(Job.__table__.c.id == JOB_ID)
                ).one()
            assert row.lease_expires_at == NOW + timedelta(seconds=90)
            assert row.worker_heartbeat_at == NOW + timedelta(seconds=30)
            return JobExecutionResult(outcome=JobOutcome.SUCCEEDED)
        finally:
            runtime_holder[0].request_shutdown()

    runtime = _runtime(
        settings=_settings(WORKER_LEASE_SECONDS=60),
        registry=HandlerRegistry([_Handler("analysis_run", _run)]),
        session_factory=session_factory,
        event_logger=_log,
        clock=_clock,
        heartbeat_interval_seconds=0.01,
    )
    runtime_holder.append(runtime)
    runtime.run()

    state = _row_state(engine)
    assert state["status"] == JOB_STATUS_SUCCEEDED
    assert state["lease_token"] is None
    assert any(e["event"] == "job.heartbeat_renewed" for e in events)


def test_heartbeat_stops_before_failure_persistence(session_factory, engine) -> None:
    _seed_job(session_factory)
    events, log = _collect_events()
    renewed = threading.Event()
    runtime_holder: list[WorkerRuntime] = []

    def _log(**kwargs: object) -> None:
        log(**kwargs)
        if kwargs.get("event") == "job.heartbeat_renewed":
            renewed.set()

    def _run(_context: JobExecutionContext) -> JobExecutionResult:
        assert renewed.wait(timeout=5)
        runtime_holder[0].request_shutdown()
        raise RetryableJobError(code="transient_error", message="Transient failure.")

    runtime = _runtime(
        settings=_settings(),
        registry=HandlerRegistry([_Handler("analysis_run", _run)]),
        session_factory=session_factory,
        event_logger=_log,
        clock=lambda: NOW,
        heartbeat_interval_seconds=0.01,
    )
    runtime_holder.append(runtime)
    runtime.run()

    heartbeat_indexes = [
        i for i, e in enumerate(events) if e["event"] == "job.heartbeat_renewed"
    ]
    failed_index = next(
        i for i, e in enumerate(events) if e.get("outcome") == "failed"
    )
    assert heartbeat_indexes
    assert max(heartbeat_indexes) < failed_index
    count = len(heartbeat_indexes)
    time.sleep(0.06)
    assert sum(e["event"] == "job.heartbeat_renewed" for e in events) == count
    assert _row_state(engine)["status"] == JOB_STATUS_FAILED


def test_heartbeat_lease_lost_stops_renewal_and_does_not_overwrite_row(
    session_factory, engine
) -> None:
    _seed_job(session_factory)
    events, log = _collect_events()
    lease_lost = threading.Event()
    runtime_holder: list[WorkerRuntime] = []
    stolen_token = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"

    def _stealing_heartbeat(session, request):
        # Steal ownership in a separate short transaction, then signal loss.
        with session_factory() as steal_session, steal_session.begin():
            steal_session.execute(
                Job.__table__.update()
                .where(Job.__table__.c.id == request.job_id)
                .values(lease_token=stolen_token)
            )
        raise LeaseLostError()

    def _run(_context: JobExecutionContext) -> JobExecutionResult:
        assert lease_lost.wait(timeout=5)
        runtime_holder[0].request_shutdown()
        return JobExecutionResult(outcome=JobOutcome.SUCCEEDED)

    with patch.object(runtime_module, "heartbeat_executable_job", _stealing_heartbeat):
        runtime = _runtime(
            settings=_settings(),
            registry=HandlerRegistry([_Handler("analysis_run", _run)]),
            session_factory=session_factory,
            event_logger=lambda **kwargs: (
                lease_lost.set()
                if kwargs.get("event") == "job.heartbeat_lease_lost"
                else None,
                log(**kwargs),
            ),
            clock=lambda: NOW,
            heartbeat_interval_seconds=0.01,
        )
        runtime_holder.append(runtime)
        runtime.run()

    assert any(e["event"] == "job.heartbeat_lease_lost" for e in events)
    assert not any(e.get("outcome") == "succeeded" for e in events)
    state = _row_state(engine)
    assert state["status"] == JOB_STATUS_RUNNING
    assert state["lease_token"] == stolen_token


def test_timeout_abandons_handler_and_stops_heartbeat_renewal(
    session_factory, engine
) -> None:
    _seed_job(session_factory)
    events, log = _collect_events()
    release = threading.Event()
    runtime_holder: list[WorkerRuntime] = []
    heartbeat_counts_at_abandonment: list[int] = []

    def _log(**kwargs: object) -> None:
        log(**kwargs)
        if kwargs.get("event") == "job.abandoned":
            heartbeat_counts_at_abandonment.append(
                sum(e["event"] == "job.heartbeat_renewed" for e in events)
            )
            runtime_holder[0].request_shutdown()

    def _blocked(_context: JobExecutionContext) -> JobExecutionResult:
        release.wait(timeout=2)
        return JobExecutionResult(outcome=JobOutcome.SUCCEEDED)

    runtime = _runtime(
        settings=_settings(),
        registry=HandlerRegistry([_Handler("analysis_run", _blocked)]),
        session_factory=session_factory,
        event_logger=_log,
        clock=lambda: NOW,
        timeout_seconds=0.1,
        heartbeat_interval_seconds=0.005,
    )
    runtime_holder.append(runtime)
    try:
        runtime.run()
    finally:
        release.set()

    assert heartbeat_counts_at_abandonment
    assert heartbeat_counts_at_abandonment[0] >= 1
    time.sleep(0.06)
    assert (
        sum(e["event"] == "job.heartbeat_renewed" for e in events)
        == heartbeat_counts_at_abandonment[0]
    )
    state = _row_state(engine)
    assert state["status"] == JOB_STATUS_FAILED
    assert state["error_code"] == "execution_timeout"


def test_shutdown_while_heartbeat_active_does_not_leak_thread(
    session_factory, engine
) -> None:
    _seed_job(session_factory)
    _, log = _collect_events()
    renewed = threading.Event()
    release_handler = threading.Event()

    def _run(_context: JobExecutionContext) -> JobExecutionResult:
        assert renewed.wait(timeout=5)
        assert release_handler.wait(timeout=5)
        return JobExecutionResult(outcome=JobOutcome.SUCCEEDED)

    runtime = _runtime(
        settings=_settings(),
        registry=HandlerRegistry([_Handler("analysis_run", _run)]),
        session_factory=session_factory,
        event_logger=lambda **kwargs: (
            renewed.set() if kwargs.get("event") == "job.heartbeat_renewed" else None,
            log(**kwargs),
        ),
        clock=lambda: NOW,
        heartbeat_interval_seconds=0.01,
    )
    worker_thread = threading.Thread(target=runtime.run, daemon=True)
    try:
        worker_thread.start()
        assert renewed.wait(timeout=5)
        runtime.request_shutdown()
        release_handler.set()
        worker_thread.join(timeout=5)
    finally:
        release_handler.set()

    assert not worker_thread.is_alive()
    assert not any(
        t.name.startswith("job-heartbeat-") and t.is_alive()
        for t in threading.enumerate()
    )
    assert _row_state(engine)["status"] == JOB_STATUS_SUCCEEDED


def test_heartbeat_recoverable_db_error_does_not_claim_success_or_corrupt_lease(
    session_factory, engine
) -> None:
    _seed_job(session_factory)
    events, log = _collect_events()
    failed = threading.Event()
    runtime_holder: list[WorkerRuntime] = []

    def _run(_context: JobExecutionContext) -> JobExecutionResult:
        assert failed.wait(timeout=5)
        runtime_holder[0].request_shutdown()
        return JobExecutionResult(outcome=JobOutcome.SUCCEEDED)

    with patch.object(
        runtime_module,
        "heartbeat_executable_job",
        side_effect=OperationalError("SELECT 1", {}, Exception("connection lost")),
    ):
        runtime = _runtime(
            settings=_settings(),
            registry=HandlerRegistry([_Handler("analysis_run", _run)]),
            session_factory=session_factory,
            event_logger=lambda **kwargs: (
                failed.set() if kwargs.get("event") == "job.heartbeat_error" else None,
                log(**kwargs),
            ),
            clock=lambda: NOW,
            heartbeat_interval_seconds=0.01,
        )
        runtime_holder.append(runtime)
        runtime.run()

    errors = [e for e in events if e["event"] == "job.heartbeat_error"]
    assert errors
    assert all(e.get("error_code") == "persistence_unavailable" for e in errors)
    assert not any(e["event"] == "job.heartbeat_renewed" for e in events)
    assert any(e.get("outcome") == "succeeded" for e in events)
    assert _row_state(engine)["status"] == JOB_STATUS_SUCCEEDED


def test_heartbeat_unexpected_exception_is_contained(
    session_factory, engine
) -> None:
    _seed_job(session_factory)
    events, log = _collect_events()
    failed = threading.Event()
    runtime_holder: list[WorkerRuntime] = []

    def _run(_context: JobExecutionContext) -> JobExecutionResult:
        assert failed.wait(timeout=5)
        runtime_holder[0].request_shutdown()
        return JobExecutionResult(outcome=JobOutcome.SUCCEEDED)

    with patch.object(
        runtime_module,
        "heartbeat_executable_job",
        side_effect=RuntimeError("unexpected heartbeat failure"),
    ):
        runtime = _runtime(
            settings=_settings(),
            registry=HandlerRegistry([_Handler("analysis_run", _run)]),
            session_factory=session_factory,
            event_logger=lambda **kwargs: (
                failed.set() if kwargs.get("event") == "job.heartbeat_error" else None,
                log(**kwargs),
            ),
            clock=lambda: NOW,
            heartbeat_interval_seconds=0.01,
        )
        runtime_holder.append(runtime)
        runtime.run()

    errors = [e for e in events if e["event"] == "job.heartbeat_error"]
    assert len(errors) == 1
    assert errors[0].get("error_code") == "handler_error"
    assert not any(
        t.name.startswith("job-heartbeat-") and t.is_alive()
        for t in threading.enumerate()
    )
    assert _row_state(engine)["status"] == JOB_STATUS_SUCCEEDED


def test_recovery_requeues_expired_running_job_and_claims_it(
    session_factory, engine
) -> None:
    _seed_running_job(session_factory)
    events, log = _collect_events()
    runtime_holder: list[WorkerRuntime] = []

    def _run(_context: JobExecutionContext) -> JobExecutionResult:
        runtime_holder[0].request_shutdown()
        return JobExecutionResult(outcome=JobOutcome.SUCCEEDED)

    runtime = _runtime(
        settings=_settings(),
        registry=HandlerRegistry([_Handler("analysis_run", _run)]),
        session_factory=session_factory,
        event_logger=log,
        clock=lambda: NOW,
    )
    runtime_holder.append(runtime)
    runtime.run()

    state = _row_state(engine)
    assert state["status"] == JOB_STATUS_SUCCEEDED
    assert state["attempts"] == 2  # abandoned start + recovered claim
    assert state["lease_token"] is None
    assert sum(e["event"] == "job.started" for e in events) == 1


def test_recovery_exhausts_expired_running_job(session_factory, engine) -> None:
    _seed_running_job(session_factory, attempts=1, max_attempts=1)
    events, log = _collect_events()
    sleeps: list[float] = []
    runtime = _runtime(
        settings=_settings(),
        registry=HandlerRegistry([_Handler("analysis_run", lambda ctx: None)]),  # type: ignore[list-item]
        session_factory=session_factory,
        event_logger=log,
        clock=lambda: NOW,
        monotonic=lambda: len(sleeps) * 0.5,
        stop_check=lambda: len(sleeps) >= 1,
    )
    runtime._sleep = sleeps.append  # type: ignore[method-assign]
    runtime.run()

    state = _row_state(engine)
    assert state["status"] == JOB_STATUS_EXHAUSTED
    assert state["attempts"] == 1
    assert state["lease_token"] is None
    assert not any(e["event"] == "job.started" for e in events)


def test_recovery_ignores_live_marker_and_non_running_rows(
    session_factory, engine
) -> None:
    _seed_running_job(session_factory, lease_expires_at=NOW + timedelta(seconds=60))
    _seed_running_job(
        session_factory,
        job_id=SECOND_JOB_ID,
        lease_token=None,
        lease_expires_at=NOW - timedelta(seconds=1),
    )
    _seed_running_job(
        session_factory,
        job_id=THIRD_JOB_ID,
        lease_expires_at=None,
    )
    _seed_running_job(
        session_factory,
        job_id="10000000-0000-4000-8000-000000000004",
        job_kind=JOB_KIND_MARKER,
        job_type=MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY,
        status=JOB_STATUS_COMPLETED,
        lease_token=None,
        lease_expires_at=None,
    )
    _seed_running_job(
        session_factory,
        job_id="10000000-0000-4000-8000-000000000005",
        status=JOB_STATUS_FAILED,
        lease_token=None,
        lease_expires_at=None,
    )
    sleeps: list[float] = []
    events, log = _collect_events()
    runtime = _runtime(
        settings=_settings(),
        registry=HandlerRegistry([_Handler("analysis_run", lambda ctx: None)]),  # type: ignore[list-item]
        session_factory=session_factory,
        event_logger=log,
        clock=lambda: NOW,
        monotonic=lambda: len(sleeps) * 0.5,
        stop_check=lambda: len(sleeps) >= 1,
    )
    runtime._sleep = sleeps.append  # type: ignore[method-assign]
    runtime.run()

    for job_id in (
        JOB_ID,
        SECOND_JOB_ID,
        THIRD_JOB_ID,
        "10000000-0000-4000-8000-000000000004",
        "10000000-0000-4000-8000-000000000005",
    ):
        with engine.connect() as connection:
            row = connection.execute(
                select(Job.__table__.c.status, Job.__table__.c.lease_token).where(
                    Job.__table__.c.id == job_id
                )
            ).one()
        if job_id == "10000000-0000-4000-8000-000000000004":
            assert row.status == JOB_STATUS_COMPLETED
        elif job_id == "10000000-0000-4000-8000-000000000005":
            assert row.status == JOB_STATUS_FAILED
        elif job_id == JOB_ID:
            assert row.status == JOB_STATUS_RUNNING
            assert row.lease_token == "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        else:
            assert row.status == JOB_STATUS_RUNNING
    assert not any(e["event"] == "job.started" for e in events)


def test_recovery_stale_lease_token_candidate_is_rejected_by_cas(
    session_factory, engine
) -> None:
    from app.worker.recovery_service import ExpiredLeaseCandidate

    _seed_running_job(session_factory)
    events, log = _collect_events()
    runtime_holder: list[WorkerRuntime] = []

    def _stale_scan(*_args: object, **_kwargs: object):
        runtime_holder[0].request_shutdown()
        return [
            ExpiredLeaseCandidate(
                job_id=JOB_ID,
                job_type="analysis_run",
                lease_token="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
            )
        ]

    with patch.object(runtime_module, "discover_expired_executable_leases", _stale_scan):
        runtime = _runtime(
            settings=_settings(),
            registry=HandlerRegistry([_Handler("analysis_run", lambda ctx: None)]),  # type: ignore[list-item]
            session_factory=session_factory,
            event_logger=log,
            clock=lambda: NOW,
        )
        runtime_holder.append(runtime)
        runtime.run()

    state = _row_state(engine)
    assert state["status"] == JOB_STATUS_RUNNING
    assert state["lease_token"] == "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    assert not any(e["event"] == "job.started" for e in events)


def test_recovery_database_error_does_not_crash_or_claim_transition(
    session_factory, engine
) -> None:
    _seed_running_job(session_factory)
    events, log = _collect_events()
    sleeps: list[float] = []
    runtime = _runtime(
        settings=_settings(),
        registry=HandlerRegistry([_Handler("analysis_run", lambda ctx: None)]),  # type: ignore[list-item]
        session_factory=session_factory,
        event_logger=log,
        clock=lambda: NOW,
        monotonic=lambda: len(sleeps) * 0.5,
        stop_check=lambda: len(sleeps) >= 1,
    )
    runtime._sleep = sleeps.append  # type: ignore[method-assign]
    with patch.object(
        runtime_module,
        "recover_expired_executable_job",
        side_effect=OperationalError("UPDATE jobs", {}, Exception("connection lost")),
    ):
        runtime.run()

    assert any(
        e["event"] == "worker.poll_error"
        and e.get("error_code") == "persistence_unavailable"
        for e in events
    )
    state = _row_state(engine)
    assert state["status"] == JOB_STATUS_RUNNING
    assert state["lease_token"] == "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


def test_failed_job_is_not_automatically_requeued(session_factory, engine) -> None:
    with session_factory() as session, session.begin():
        session.add(
            Job(
                id=JOB_ID,
                job_kind=JOB_KIND_EXECUTABLE,
                job_type="analysis_run",
                payload={"repository_id": REPO_ID, "user_id": USER_ID, "commit_sha": COMMIT_SHA},
                status=JOB_STATUS_FAILED,
                attempts=1,
                max_attempts=3,
                available_at=NOW - timedelta(seconds=10),
                idempotency_key="runtime-failed-1",
            )
        )
    events, log = _collect_events()
    sleeps: list[float] = []
    runtime = _runtime(
        settings=_settings(),
        registry=HandlerRegistry([_Handler("analysis_run", lambda ctx: None)]),  # type: ignore[list-item]
        session_factory=session_factory,
        event_logger=log,
        clock=lambda: NOW,
        monotonic=lambda: len(sleeps) * 0.5,
        stop_check=lambda: len(sleeps) >= 1,
    )
    runtime._sleep = sleeps.append  # type: ignore[method-assign]
    runtime.run()

    state = _row_state(engine)
    assert state["status"] == JOB_STATUS_FAILED
    assert state["attempts"] == 1
    assert not any(e["event"] == "job.started" for e in events)


def _counting_factory(
    base_factory: Callable[[], Session], calls: list[str], label: str
) -> Callable[[], Session]:
    def _make() -> Session:
        calls.append(label)
        return base_factory()

    return _make


class _DisposableEngine:
    def __init__(self, name: str, *, fail_on_dispose: bool = False) -> None:
        self.name = name
        self.dispose_count = 0
        self.fail_on_dispose = fail_on_dispose

    def dispose(self) -> None:
        self.dispose_count += 1
        if self.fail_on_dispose:
            raise RuntimeError(f"{self.name} dispose failure")


def test_heartbeat_uses_separate_factory_while_context_uses_worker_factory(
    session_factory, engine
) -> None:
    _seed_job(session_factory)
    events, log = _collect_events()
    renewed = threading.Event()
    runtime_holder: list[WorkerRuntime] = []
    worker_calls: list[str] = []
    heartbeat_calls: list[str] = []
    worker_factory = _counting_factory(session_factory, worker_calls, "worker")
    heartbeat_factory = _counting_factory(session_factory, heartbeat_calls, "heartbeat")
    contexts: list[JobExecutionContext] = []

    def _log(**kwargs: object) -> None:
        log(**kwargs)
        if kwargs.get("event") == "job.heartbeat_renewed":
            renewed.set()

    def _run(context: JobExecutionContext) -> JobExecutionResult:
        contexts.append(context)
        worker_calls_before = len(worker_calls)
        assert renewed.wait(timeout=5)
        assert heartbeat_calls
        # No worker-pool DB work occurs while the handler is in flight.
        assert len(worker_calls) == worker_calls_before
        runtime_holder[0].request_shutdown()
        return JobExecutionResult(outcome=JobOutcome.SUCCEEDED)

    runtime = _runtime(
        settings=_settings(WORKER_LEASE_SECONDS=60),
        registry=HandlerRegistry([_Handler("analysis_run", _run)]),
        session_factory=worker_factory,
        heartbeat_session_factory=heartbeat_factory,
        event_logger=_log,
        clock=lambda: NOW,
        heartbeat_interval_seconds=0.01,
    )
    runtime_holder.append(runtime)
    runtime.run()

    assert len(contexts) == 1
    assert contexts[0].session_factory is worker_factory
    assert runtime._heartbeat_session_factory is heartbeat_factory
    assert heartbeat_calls
    assert any(e["event"] == "job.heartbeat_renewed" for e in events)
    assert _row_state(engine)["status"] == JOB_STATUS_SUCCEEDED


def test_injected_session_factory_is_reused_for_heartbeat_and_non_callable_rejected(
    session_factory,
) -> None:
    runtime = _runtime(
        settings=_settings(),
        registry=HandlerRegistry([_Handler("analysis_run", lambda ctx: None)]),  # type: ignore[list-item]
        session_factory=session_factory,
        event_logger=_collect_events()[1],
    )

    assert runtime._heartbeat_session_factory is session_factory

    with pytest.raises(TypeError, match="heartbeat_session_factory must be callable"):
        WorkerRuntime(
            settings=_settings(),
            registry=HandlerRegistry([_Handler("analysis_run", lambda ctx: None)]),  # type: ignore[list-item]
            session_factory=session_factory,
            heartbeat_session_factory=object(),  # type: ignore[arg-type]
        )


def test_run_worker_honors_injected_heartbeat_factory_without_creating_engines(
    session_factory, engine
) -> None:
    from app.database import connection as connection_module

    _seed_job(session_factory)
    events, log = _collect_events()
    renewed = threading.Event()
    runtime_holder: list[WorkerRuntime] = []
    worker_calls: list[str] = []
    heartbeat_calls: list[str] = []
    worker_factory = _counting_factory(session_factory, worker_calls, "worker")
    heartbeat_factory = _counting_factory(session_factory, heartbeat_calls, "heartbeat")
    contexts: list[JobExecutionContext] = []

    def _log(**kwargs: object) -> None:
        log(**kwargs)
        if kwargs.get("event") == "job.heartbeat_renewed":
            renewed.set()

    def _run(context: JobExecutionContext) -> JobExecutionResult:
        contexts.append(context)
        assert renewed.wait(timeout=5)
        runtime_holder[0].request_shutdown()
        return JobExecutionResult(outcome=JobOutcome.SUCCEEDED)

    runtime = _runtime(
        settings=_settings(WORKER_LEASE_SECONDS=60),
        registry=HandlerRegistry([_Handler("analysis_run", _run)]),
        session_factory=worker_factory,
        heartbeat_session_factory=heartbeat_factory,
        event_logger=_log,
        clock=lambda: NOW,
        heartbeat_interval_seconds=0.01,
    )
    runtime_holder.append(runtime)

    with (
        patch.object(
            connection_module,
            "create_worker_engine",
            side_effect=AssertionError("must not create worker engine"),
        ),
        patch.object(
            connection_module,
            "create_heartbeat_engine",
            side_effect=AssertionError("must not create heartbeat engine"),
        ),
        patch.object(runtime_module, "WorkerRuntime", return_value=runtime),
    ):
        run_worker(
            registry=runtime._registry,
            settings=_settings(WORKER_LEASE_SECONDS=60),
            session_factory=worker_factory,
            heartbeat_session_factory=heartbeat_factory,
            install_signal_handlers=False,
        )

    assert len(contexts) == 1
    assert contexts[0].session_factory is worker_factory
    assert runtime._heartbeat_session_factory is heartbeat_factory
    assert heartbeat_calls
    assert any(e["event"] == "job.heartbeat_renewed" for e in events)
    assert _row_state(engine)["status"] == JOB_STATUS_SUCCEEDED


@pytest.mark.parametrize("raise_in_runtime", [False, True])
def test_run_worker_disposes_only_engines_it_creates(raise_in_runtime: bool) -> None:
    from app.database import connection as connection_module
    from app.database import session as session_module

    worker_engine = _DisposableEngine("worker")
    heartbeat_engine = _DisposableEngine("heartbeat")
    def _dummy_factory() -> Session:
        raise AssertionError("dummy factory must not be called")

    dummy_factory = _dummy_factory

    def _run(_self: WorkerRuntime) -> None:
        if raise_in_runtime:
            raise RuntimeError("runtime boom")

    with (
        patch.object(
            connection_module, "create_worker_engine", return_value=worker_engine
        ) as create_worker_mock,
        patch.object(
            connection_module, "create_heartbeat_engine", return_value=heartbeat_engine
        ) as create_heartbeat_mock,
        patch.object(
            session_module, "create_worker_session_factory", return_value=dummy_factory
        ),
        patch.object(
            session_module,
            "create_heartbeat_session_factory",
            return_value=dummy_factory,
        ),
        patch.object(
            connection_module.engine,
            "dispose",
            side_effect=AssertionError("API engine must never be disposed"),
        ),
        patch.object(runtime_module.WorkerRuntime, "run", _run),
    ):
        if raise_in_runtime:
            with pytest.raises(RuntimeError, match="runtime boom"):
                run_worker(
                    registry=HandlerRegistry([_Handler("analysis_run", lambda ctx: None)]),  # type: ignore[list-item]
                    settings=_settings(),
                    install_signal_handlers=False,
                )
        else:
            run_worker(
                registry=HandlerRegistry([_Handler("analysis_run", lambda ctx: None)]),  # type: ignore[list-item]
                settings=_settings(),
                install_signal_handlers=False,
            )

    assert create_worker_mock.call_count == 1
    assert create_heartbeat_mock.call_count == 1
    assert worker_engine.dispose_count == 1
    assert heartbeat_engine.dispose_count == 1


@pytest.mark.parametrize("raise_in_runtime", [False, True])
def test_run_worker_disposes_all_owned_engines_when_first_dispose_fails(
    raise_in_runtime: bool,
) -> None:
    from app.database import connection as connection_module
    from app.database import session as session_module

    worker_engine = _DisposableEngine("worker", fail_on_dispose=True)
    heartbeat_engine = _DisposableEngine("heartbeat", fail_on_dispose=True)

    def _dummy_factory() -> Session:
        raise AssertionError("dummy factory must not be called")

    dummy_factory = _dummy_factory

    def _run(_self: WorkerRuntime) -> None:
        if raise_in_runtime:
            raise RuntimeError("original runtime failure")

    with (
        patch.object(
            connection_module, "create_worker_engine", return_value=worker_engine
        ),
        patch.object(
            connection_module, "create_heartbeat_engine", return_value=heartbeat_engine
        ),
        patch.object(
            session_module, "create_worker_session_factory", return_value=dummy_factory
        ),
        patch.object(
            session_module,
            "create_heartbeat_session_factory",
            return_value=dummy_factory,
        ),
        patch.object(
            connection_module.engine,
            "dispose",
            side_effect=AssertionError("API engine must never be disposed"),
        ),
        patch.object(runtime_module.WorkerRuntime, "run", _run),
    ):
        if raise_in_runtime:
            with pytest.raises(RuntimeError, match="original runtime failure"):
                run_worker(
                    registry=HandlerRegistry([_Handler("analysis_run", lambda ctx: None)]),  # type: ignore[list-item]
                    settings=_settings(),
                    install_signal_handlers=False,
                )
        else:
            # First disposal error is preserved and propagated after all
            # owned engines are attempted, not silently swallowed.
            with pytest.raises(RuntimeError, match="worker dispose failure"):
                run_worker(
                    registry=HandlerRegistry([_Handler("analysis_run", lambda ctx: None)]),  # type: ignore[list-item]
                    settings=_settings(),
                    install_signal_handlers=False,
                )

    assert worker_engine.dispose_count == 1
    assert heartbeat_engine.dispose_count == 1


def test_run_worker_partial_initialization_failure_disposes_created_engine() -> None:
    from app.database import connection as connection_module

    worker_engine = _DisposableEngine("worker")
    original_sigint = signal.getsignal(signal.SIGINT)
    original_sigterm = signal.getsignal(signal.SIGTERM)

    with (
        patch.object(
            connection_module, "create_worker_engine", return_value=worker_engine
        ),
        patch.object(
            connection_module,
            "create_heartbeat_engine",
            side_effect=RuntimeError("heartbeat engine init failed"),
        ),
        patch.object(
            connection_module.engine,
            "dispose",
            side_effect=AssertionError("API engine must never be disposed"),
        ),
        pytest.raises(RuntimeError, match="heartbeat engine init failed"),
    ):
        run_worker(
            registry=HandlerRegistry([_Handler("analysis_run", lambda ctx: None)]),  # type: ignore[list-item]
            settings=_settings(),
            install_signal_handlers=True,
        )

    assert worker_engine.dispose_count == 1
    assert signal.getsignal(signal.SIGINT) is original_sigint
    assert signal.getsignal(signal.SIGTERM) is original_sigterm


def test_run_worker_does_not_dispose_injected_factories_on_exception(
    session_factory,
) -> None:
    from app.database import connection as connection_module

    injected_heartbeat_factory = _counting_factory(session_factory, [], "heartbeat")

    def _run(_self: WorkerRuntime) -> None:
        raise RuntimeError("runtime boom")

    with (
        patch.object(
            connection_module,
            "create_worker_engine",
            side_effect=AssertionError("must not create worker engine"),
        ),
        patch.object(
            connection_module,
            "create_heartbeat_engine",
            side_effect=AssertionError("must not create heartbeat engine"),
        ),
        patch.object(runtime_module.WorkerRuntime, "run", _run),
        pytest.raises(RuntimeError, match="runtime boom"),
    ):
        run_worker(
            registry=HandlerRegistry([_Handler("analysis_run", lambda ctx: None)]),  # type: ignore[list-item]
            settings=_settings(),
            session_factory=session_factory,
            heartbeat_session_factory=injected_heartbeat_factory,
            install_signal_handlers=False,
        )


def test_stalled_heartbeat_io_emits_recoverable_error_without_blocking_worker_factory(
    session_factory, engine
) -> None:
    _seed_job(session_factory)
    events, log = _collect_events()
    heartbeat_attempt_started = threading.Event()
    worker_pool_check_done = threading.Event()
    release_heartbeat = threading.Event()
    runtime_holder: list[WorkerRuntime] = []
    live_heartbeats_at_terminal: list[bool] = []

    def _stalling_heartbeat_executable_job(_session: Session, _request: object) -> None:
        heartbeat_attempt_started.set()
        assert release_heartbeat.wait(timeout=10)
        # Mirrors PyMySQL's CR_SERVER_LOST (2013) wrapped by SQLAlchemy.
        raise OperationalError(
            "UPDATE jobs", {}, Exception("Lost connection to MySQL server during query")
        )

    def _log(**kwargs: object) -> None:
        log(**kwargs)
        if kwargs.get("event") in ("job.succeeded", "job.failed"):
            live_heartbeats_at_terminal.append(
                any(
                    t.name.startswith("job-heartbeat-") and t.is_alive()
                    for t in threading.enumerate()
                )
            )

    def _run(_context: JobExecutionContext) -> JobExecutionResult:
        assert heartbeat_attempt_started.wait(timeout=5)
        # The worker factory/pool remains usable while heartbeat I/O is stalled.
        with session_factory() as session:
            row = session.execute(
                select(Job.__table__.c.status).where(Job.__table__.c.id == JOB_ID)
            ).one()
            assert row.status == JOB_STATUS_RUNNING
        worker_pool_check_done.set()
        runtime_holder[0].request_shutdown()
        return JobExecutionResult(outcome=JobOutcome.SUCCEEDED)

    with patch.object(
        runtime_module,
        "heartbeat_executable_job",
        _stalling_heartbeat_executable_job,
    ):
        runtime = _runtime(
            settings=_settings(WORKER_LEASE_SECONDS=60),
            registry=HandlerRegistry([_Handler("analysis_run", _run)]),
            session_factory=session_factory,
            heartbeat_session_factory=session_factory,
            event_logger=_log,
            clock=lambda: NOW,
            heartbeat_interval_seconds=0.01,
        )
        runtime_holder.append(runtime)
        worker_thread = threading.Thread(target=runtime.run)
        worker_thread.start()
        try:
            assert worker_pool_check_done.wait(timeout=5)
            assert _row_state(engine)["status"] == JOB_STATUS_RUNNING
        finally:
            release_heartbeat.set()
            worker_thread.join(timeout=10)

    assert not worker_thread.is_alive()
    assert live_heartbeats_at_terminal == [False]
    assert any(
        e["event"] == "job.heartbeat_error"
        and e.get("error_code") == "persistence_unavailable"
        for e in events
    )
    assert not any(e["event"] == "job.heartbeat_renewed" for e in events)
    assert _row_state(engine)["status"] == JOB_STATUS_SUCCEEDED
    assert not any(
        t.name.startswith("job-heartbeat-") and t.is_alive()
        for t in threading.enumerate()
    )
