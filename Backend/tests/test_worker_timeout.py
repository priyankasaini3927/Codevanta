"""Deterministic unit tests for best-effort worker execution timeout handling.

These tests use an injected monotonic clock and ``threading.Event`` barriers so
no test relies on long wall-clock sleeps. SQLite is used for lifecycle-failure
integration; MySQL coverage lives in ``test_worker_timeout_mysql.py``.
"""

from __future__ import annotations

import ast
import threading
import time
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import FrozenInstanceError, fields
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.core.job_lifecycle import (
    JOB_KIND_EXECUTABLE,
    JOB_STATUS_EXHAUSTED,
    JOB_STATUS_FAILED,
    JOB_STATUS_RUNNING,
)
from app.models.job import Job
from app.worker import timeout as timeout_module
from app.worker.contracts import (
    ClaimedJob,
    JobExecutionContext,
    JobExecutionResult,
    JobFailureClass,
    JobOutcome,
)
from app.worker.errors import LeaseLostError, RetryableJobError, TerminalJobError
from app.worker.failure_service import fail_executable_job
from app.worker.timeout import (
    EXECUTION_TIMEOUT_ERROR_CODE,
    EXECUTION_TIMEOUT_ERROR_MESSAGE,
    AbandonedExecution,
    build_timeout_failure_request,
    run_handler_with_timeout,
    validate_timeout_seconds,
)

NOW = datetime(2026, 1, 1, 12, 0, 0)
LEASE_EXPIRY = NOW + timedelta(seconds=300)
REPO_ID = "22222222-2222-4222-8222-222222222222"
USER_ID = "55555555-5555-4555-8555-555555555555"
COMMIT_SHA = "a" * 40
JOB_ID = "11111111-1111-4111-8111-111111111111"
LEASE_TOKEN = "33333333-3333-4333-8333-333333333333"
OLD_TOKEN = "44444444-4444-4444-8444-444444444444"
SECRET = "ghp_abcdefghijklmnopqrstuvwxyz123456"
_TIMEOUT_SOURCE = Path(timeout_module.__file__).resolve()
_TEST_EVENT_TIMEOUT = 5.0


def _settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "DATABASE_URL": "mysql+pymysql://test_user:test_pass@localhost:3306/test_codevanta",
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def _claimed_job(**overrides: object) -> ClaimedJob:
    base: dict[str, object] = {
        "job_id": JOB_ID,
        "job_type": "analysis_run",
        "payload": {
            "repository_id": REPO_ID,
            "user_id": USER_ID,
            "commit_sha": COMMIT_SHA,
        },
        "attempts": 1,
        "max_attempts": 3,
        "lease_token": LEASE_TOKEN,
        "lease_expires_at": LEASE_EXPIRY,
    }
    base.update(overrides)
    return ClaimedJob(**base)


def _forbidden_session_factory() -> None:
    raise AssertionError("the timeout wrapper must not open a session")


def _context(
    *,
    job: ClaimedJob | None = None,
    settings: Settings | None = None,
    clock=None,
    session_factory=None,
) -> JobExecutionContext:
    return JobExecutionContext(
        job=job or _claimed_job(),
        worker_id="worker-1",
        settings=settings or _settings(),
        clock=clock or (lambda: NOW),
        session_factory=session_factory or _forbidden_session_factory,  # type: ignore[arg-type]
    )


def _scripted_clock(*values: float):
    iterator = iter(values)
    last = values[-1]

    def _clock() -> float:
        try:
            return next(iterator)
        except StopIteration:
            return last

    return _clock


class _AbandonmentRecorder:
    """Thread-safe abandonment callback that signals delivery deterministically."""

    def __init__(self) -> None:
        self.reports: list[AbandonedExecution] = []
        self.reported = threading.Event()
        self._lock = threading.Lock()

    def __call__(self, report: AbandonedExecution) -> None:
        with self._lock:
            self.reports.append(report)
        self.reported.set()

    def wait_for_report(self) -> None:
        assert self.reported.wait(timeout=_TEST_EVENT_TIMEOUT)


class _ResultHandler:
    def __init__(
        self, *, result: JobExecutionResult | None = None, record: dict | None = None
    ) -> None:
        self.job_type = "analysis_run"
        self.result = result or JobExecutionResult(outcome=JobOutcome.SUCCEEDED)
        self.record = record if record is not None else {}
        self.calls = 0

    def run(self, context: JobExecutionContext) -> JobExecutionResult:
        self.calls += 1
        self.record["thread"] = threading.current_thread()
        return self.result


class _BlockingHandler:
    def __init__(
        self,
        *,
        release: threading.Event,
        started: threading.Event,
        finished: threading.Event,
        later: str = "result",
    ) -> None:
        self.job_type = "analysis_run"
        self.release = release
        self.started = started
        self.finished = finished
        self.later = later
        self.calls = 0
        self.thread: threading.Thread | None = None

    def run(self, context: JobExecutionContext) -> JobExecutionResult:
        self.calls += 1
        self.thread = threading.current_thread()
        self.started.set()
        try:
            if not self.release.wait(timeout=_TEST_EVENT_TIMEOUT):
                raise AssertionError("blocked handler was never released by the test")
            if self.later == "raise":
                raise RuntimeError("late failure with " + SECRET)
            return JobExecutionResult(outcome=JobOutcome.SUCCEEDED)
        finally:
            self.finished.set()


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
def db(engine) -> Session:
    session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()
    try:
        yield session
    finally:
        session.close()


def _make_job(
    *,
    job_id: str = JOB_ID,
    attempts: int = 1,
    max_attempts: int = 3,
    lease_token: str | None = LEASE_TOKEN,
    lease_expires_at: datetime | None = LEASE_EXPIRY,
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
        lease_expires_at=lease_expires_at,
        started_at=NOW,
        worker_heartbeat_at=NOW,
        idempotency_key=f"timeout-{job_id}",
    )


def _seed_job(engine, job: Job) -> None:
    with sessionmaker(
        bind=engine, autoflush=False, expire_on_commit=False
    )() as session:
        session.add(job)
        session.commit()


def _row_state(db: Session, job_id: str) -> dict[str, object]:
    table = Job.__table__
    row = db.execute(
        select(
            table.c.status,
            table.c.attempts,
            table.c.max_attempts,
            table.c.last_error,
            table.c.error_code,
            table.c.lease_token,
            table.c.lease_expires_at,
            table.c.worker_heartbeat_at,
        ).where(table.c.id == job_id)
    ).one()
    return dict(row._mapping)


@pytest.mark.parametrize(
    "value",
    [
        0,
        -1,
        -0.5,
        True,
        False,
        "5",
        None,
        float("nan"),
        float("inf"),
        float("-inf"),
        300,
        301,
        3600,
    ],
)
def test_validate_timeout_seconds_rejects_invalid_values(value: object) -> None:
    with pytest.raises(ValueError):
        validate_timeout_seconds(value, lease_seconds=300)


@pytest.mark.parametrize("value", [0.001, 1, 10.5, 299.999])
def test_validate_timeout_seconds_accepts_values_strictly_below_lease(
    value: float,
) -> None:
    assert validate_timeout_seconds(value, lease_seconds=300) == float(value)


@pytest.mark.parametrize(
    "lease_seconds", [0, -1, True, False, float("nan"), float("inf"), "300"]
)
def test_validate_timeout_seconds_rejects_invalid_lease_duration(
    lease_seconds: object,
) -> None:
    with pytest.raises(ValueError):
        validate_timeout_seconds(1, lease_seconds=lease_seconds)


@pytest.mark.parametrize(
    "timeout_seconds",
    [0, -1, True, False, "1", None, float("nan"), float("inf"), 300, 301],
)
def test_run_handler_rejects_invalid_timeout_before_starting_handler(
    timeout_seconds: object,
) -> None:
    handler = _ResultHandler()

    with pytest.raises(ValueError):
        run_handler_with_timeout(
            handler,
            _context(),
            timeout_seconds=timeout_seconds,
            monotonic=_scripted_clock(100.0, 101.0),
        )

    assert handler.calls == 0


def test_run_handler_rejects_invalid_contract_inputs_before_starting_handler() -> None:
    handler = _ResultHandler()

    with pytest.raises(ValueError):
        run_handler_with_timeout(handler, object(), timeout_seconds=1)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        run_handler_with_timeout(_ResultHandler, _context(), timeout_seconds=1)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        run_handler_with_timeout(object(), _context(), timeout_seconds=1)
    with pytest.raises(ValueError):
        run_handler_with_timeout(
            _ResultHandler(),
            _context(job=_claimed_job(job_type="repo_snapshot_sync")),
            timeout_seconds=1,
        )
    with pytest.raises(ValueError):
        run_handler_with_timeout(
            handler, _context(), timeout_seconds=1, monotonic="not-callable"
        )  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        run_handler_with_timeout(
            handler,
            _context(),
            timeout_seconds=1,
            monotonic=_scripted_clock(float("nan")),
        )
    with pytest.raises(ValueError):
        run_handler_with_timeout(
            handler,
            _context(),
            timeout_seconds=1,
            monotonic=_scripted_clock(100.0, float("inf")),
        )
    with pytest.raises(ValueError):
        run_handler_with_timeout(
            handler, _context(), timeout_seconds=1, on_abandoned=object()
        )  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        run_handler_with_timeout(
            handler, _context(), timeout_seconds=1, event_factory="not-callable"
        )  # type: ignore[arg-type]

    assert handler.calls == 0


def test_successful_handler_result_is_returned_unchanged_from_daemon_thread() -> None:
    finished = threading.Event()
    record: dict[str, object] = {"finished": finished}

    class _RecordingHandler:
        job_type = "analysis_run"

        def run(self, context: JobExecutionContext) -> JobExecutionResult:
            result = JobExecutionResult(outcome=JobOutcome.SUCCEEDED)
            record["result"] = result
            record["thread"] = threading.current_thread()
            try:
                return result
            finally:
                finished.set()

    abandoned: list[AbandonedExecution] = []
    result = run_handler_with_timeout(
        _RecordingHandler(),
        _context(),
        timeout_seconds=5.0,
        monotonic=_scripted_clock(100.0, 101.0),
        on_abandoned=abandoned.append,
    )

    assert result is record["result"]
    assert result.outcome == JobOutcome.SUCCEEDED
    assert abandoned == []
    assert finished.wait(timeout=_TEST_EVENT_TIMEOUT)
    thread = record["thread"]
    assert isinstance(thread, threading.Thread)
    assert thread.daemon is True
    assert thread is not threading.current_thread()
    assert thread.name == "codevanta-job-handler"


def test_handler_failed_result_before_deadline_is_not_overridden() -> None:
    expected = JobExecutionResult(
        outcome=JobOutcome.FAILED,
        failure_class=JobFailureClass.TERMINAL,
        error_code="payload_invalid",
        error_message="Payload is not supported.",
    )
    handler = _ResultHandler(result=expected)
    abandoned: list[AbandonedExecution] = []

    result = run_handler_with_timeout(
        handler,
        _context(),
        timeout_seconds=5.0,
        monotonic=_scripted_clock(100.0, 101.0),
        on_abandoned=abandoned.append,
    )

    assert result is expected
    assert handler.calls == 1
    assert abandoned == []


@pytest.mark.parametrize(
    "error",
    [
        RetryableJobError("Temporary upstream timeout.", code="upstream_timeout"),
        TerminalJobError("Payload is not supported.", code="payload_invalid"),
        RuntimeError("unexpected handler failure"),
    ],
)
def test_handler_exception_before_deadline_propagates(error: Exception) -> None:
    class _RaisingHandler:
        job_type = "analysis_run"

        def run(self, context: JobExecutionContext) -> JobExecutionResult:
            raise error

    abandoned: list[AbandonedExecution] = []

    with pytest.raises(type(error)) as caught:
        run_handler_with_timeout(
            _RaisingHandler(),
            _context(),
            timeout_seconds=5.0,
            monotonic=_scripted_clock(100.0, 101.0),
            on_abandoned=abandoned.append,
        )

    assert caught.value is error
    assert abandoned == []


def test_handler_raised_future_timeout_error_is_not_converted_to_deadline_timeout() -> (
    None
):
    original = FutureTimeoutError("handler-level wait expired")
    original.code = "upstream_timeout"  # type: ignore[attr-defined]

    class _HandlerTimeoutHandler:
        job_type = "analysis_run"

        def run(self, context: JobExecutionContext) -> JobExecutionResult:
            raise original

    abandoned = _AbandonmentRecorder()

    with pytest.raises(FutureTimeoutError) as caught:
        run_handler_with_timeout(
            _HandlerTimeoutHandler(),
            _context(),
            timeout_seconds=5.0,
            monotonic=_scripted_clock(100.0, 101.0),
            on_abandoned=abandoned,
        )

    assert caught.value is original
    assert caught.value.code == "upstream_timeout"  # type: ignore[attr-defined]
    assert caught.value.code != EXECUTION_TIMEOUT_ERROR_CODE  # type: ignore[attr-defined]
    assert not isinstance(caught.value, RetryableJobError)
    assert abandoned.reports == []


def test_deadline_timeout_wins_when_handler_completes_immediately_after_wait_expires() -> (
    None
):
    release = threading.Event()
    started = threading.Event()
    finished = threading.Event()
    handler_error = FutureTimeoutError("handler-level wait expired")

    class _ImmediateTimeoutHandler:
        job_type = "analysis_run"

        def run(self, context: JobExecutionContext) -> JobExecutionResult:
            started.set()
            try:
                if not release.wait(timeout=_TEST_EVENT_TIMEOUT):
                    raise AssertionError("handler was never released by the test")
                raise handler_error
            finally:
                finished.set()

    class _RacingDeadlineEvent(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            expired = super().wait(timeout=timeout)
            if not expired:
                # Complete the handler with a FutureTimeoutError immediately
                # after the wait expires, before the caller resumes.
                release.set()
                assert finished.wait(timeout=_TEST_EVENT_TIMEOUT)
                assert super().wait(timeout=_TEST_EVENT_TIMEOUT)
            return expired

    abandoned = _AbandonmentRecorder()

    with pytest.raises(RetryableJobError) as caught:
        run_handler_with_timeout(
            _ImmediateTimeoutHandler(),
            _context(),
            timeout_seconds=0.01,
            monotonic=_scripted_clock(100.0, 100.0),
            on_abandoned=abandoned,
            event_factory=_RacingDeadlineEvent,
        )

    assert caught.value.code == EXECUTION_TIMEOUT_ERROR_CODE
    assert caught.value.message == EXECUTION_TIMEOUT_ERROR_MESSAGE
    assert not isinstance(caught.value, FutureTimeoutError)
    assert started.is_set()
    assert finished.is_set()
    abandoned.wait_for_report()
    assert len(abandoned.reports) == 1


def test_time_consumed_before_event_wait_reduces_handler_budget() -> None:
    wait_timeouts: list[float | None] = []

    class _RecordingEvent(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            wait_timeouts.append(timeout)
            return super().wait(timeout=timeout)

    result = run_handler_with_timeout(
        _ResultHandler(),
        _context(),
        timeout_seconds=10.0,
        # Deadline is 110.0; 2s before thread start, 2s during startup, 2s before wait.
        monotonic=_scripted_clock(100.0, 102.0, 104.0, 106.0),
        event_factory=_RecordingEvent,
    )

    assert result.outcome == JobOutcome.SUCCEEDED
    assert wait_timeouts == [4.0]


@pytest.mark.parametrize(
    ("post_start_clock", "pre_wait_clock"),
    [
        (104.0, 110.0),  # exactly at the absolute deadline
        (104.0, 111.0),  # past the absolute deadline
        (110.0, 111.0),  # expired immediately after thread start
    ],
)
def test_expired_budget_before_event_wait_abandons_without_negative_wait(
    post_start_clock: float,
    pre_wait_clock: float,
) -> None:
    wait_timeouts: list[float | None] = []
    scripted = _scripted_clock(100.0, 102.0, post_start_clock, pre_wait_clock)

    class _RecordingEvent(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            wait_timeouts.append(timeout)
            return super().wait(timeout=timeout)

    release = threading.Event()
    started = threading.Event()
    finished = threading.Event()
    handler = _BlockingHandler(release=release, started=started, finished=finished)
    abandoned = _AbandonmentRecorder()

    try:
        with pytest.raises(RetryableJobError) as caught:
            run_handler_with_timeout(
                handler,
                _context(),
                timeout_seconds=10.0,
                monotonic=scripted,
                on_abandoned=abandoned,
                event_factory=_RecordingEvent,
            )
    finally:
        release.set()

    assert caught.value.code == EXECUTION_TIMEOUT_ERROR_CODE
    assert caught.value.message == EXECUTION_TIMEOUT_ERROR_MESSAGE
    assert wait_timeouts == []
    abandoned.wait_for_report()
    assert len(abandoned.reports) == 1
    assert finished.wait(timeout=_TEST_EVENT_TIMEOUT)


def test_timeout_raises_retryable_error_while_handler_remains_blocked() -> None:
    release = threading.Event()
    started = threading.Event()
    finished = threading.Event()
    handler = _BlockingHandler(release=release, started=started, finished=finished)
    abandoned = _AbandonmentRecorder()

    try:
        with pytest.raises(RetryableJobError) as caught:
            run_handler_with_timeout(
                handler,
                _context(),
                timeout_seconds=0.05,
                monotonic=_scripted_clock(100.0, 100.0),
                on_abandoned=abandoned,
            )
    finally:
        release.set()

    assert caught.value.code == EXECUTION_TIMEOUT_ERROR_CODE
    assert caught.value.message == EXECUTION_TIMEOUT_ERROR_MESSAGE
    assert started.is_set()
    assert not finished.is_set()
    assert handler.thread is not None
    assert handler.thread.daemon is True
    abandoned.wait_for_report()
    assert abandoned.reports == [
        AbandonedExecution(
            job_id=JOB_ID,
            job_type="analysis_run",
            worker_id="worker-1",
            timeout_seconds=0.05,
        )
    ]
    assert finished.wait(timeout=_TEST_EVENT_TIMEOUT)


def test_timeout_does_not_join_or_wait_for_blocked_handler() -> None:
    release = threading.Event()
    started = threading.Event()
    finished = threading.Event()
    handler = _BlockingHandler(release=release, started=started, finished=finished)

    try:
        started_at = time.monotonic()
        with pytest.raises(RetryableJobError):
            run_handler_with_timeout(
                handler,
                _context(),
                timeout_seconds=0.02,
                monotonic=_scripted_clock(0.0, 0.0),
            )
        elapsed = time.monotonic() - started_at
    finally:
        release.set()

    assert started.is_set()
    assert elapsed < 2.0
    assert finished.wait(timeout=_TEST_EVENT_TIMEOUT)


def test_timeout_before_deadline_elapsed_does_not_start_handler() -> None:
    handler = _ResultHandler()
    abandoned = _AbandonmentRecorder()

    with pytest.raises(RetryableJobError) as caught:
        run_handler_with_timeout(
            handler,
            _context(),
            timeout_seconds=0.5,
            monotonic=_scripted_clock(100.0, 101.0),
            on_abandoned=abandoned,
        )

    assert caught.value.code == EXECUTION_TIMEOUT_ERROR_CODE
    assert handler.calls == 0
    abandoned.wait_for_report()
    assert len(abandoned.reports) == 1
    assert abandoned.reports[0].timeout_seconds == 0.5


@pytest.mark.parametrize("later", ["result", "raise"])
def test_late_handler_outcome_is_discarded_without_extra_reporting(later: str) -> None:
    release = threading.Event()
    started = threading.Event()
    finished = threading.Event()
    handler = _BlockingHandler(
        release=release,
        started=started,
        finished=finished,
        later=later,
    )
    abandoned = _AbandonmentRecorder()

    try:
        with pytest.raises(RetryableJobError) as caught:
            run_handler_with_timeout(
                handler,
                _context(),
                timeout_seconds=0.02,
                monotonic=_scripted_clock(0.0, 0.0),
                on_abandoned=abandoned,
            )
    finally:
        release.set()

    assert finished.wait(timeout=_TEST_EVENT_TIMEOUT)
    abandoned.wait_for_report()
    assert abandoned.reports == [
        AbandonedExecution(
            job_id=JOB_ID,
            job_type="analysis_run",
            worker_id="worker-1",
            timeout_seconds=0.02,
        )
    ]
    assert SECRET not in str(caught.value)
    assert SECRET not in str(abandoned.reports)
    assert SECRET not in repr(abandoned.reports[0])


def test_abandonment_callback_exception_does_not_replace_timeout() -> None:
    release = threading.Event()
    started = threading.Event()
    finished = threading.Event()
    handler = _BlockingHandler(release=release, started=started, finished=finished)
    callback_started = threading.Event()

    def _failing_callback(report: AbandonedExecution) -> None:
        callback_started.set()
        raise RuntimeError("reporting failed with " + SECRET)

    try:
        with pytest.raises(RetryableJobError) as caught:
            run_handler_with_timeout(
                handler,
                _context(),
                timeout_seconds=0.02,
                monotonic=_scripted_clock(0.0, 0.0),
                on_abandoned=_failing_callback,
            )
    finally:
        release.set()

    assert caught.value.code == EXECUTION_TIMEOUT_ERROR_CODE
    assert caught.value.message == EXECUTION_TIMEOUT_ERROR_MESSAGE
    assert SECRET not in str(caught.value)
    assert callback_started.wait(timeout=_TEST_EVENT_TIMEOUT)
    assert finished.wait(timeout=_TEST_EVENT_TIMEOUT)


@pytest.mark.parametrize("failure_mode", ["construct", "start"])
def test_reporting_thread_failure_does_not_replace_timeout(failure_mode: str) -> None:
    release = threading.Event()
    started = threading.Event()
    finished = threading.Event()
    handler = _BlockingHandler(release=release, started=started, finished=finished)
    abandoned = _AbandonmentRecorder()
    real_thread = timeout_module.threading.Thread

    class _UnstartableThread:
        def start(self) -> None:
            raise RuntimeError("can't start new thread")

    def _thread_factory(*args: object, **kwargs: object) -> object:
        if kwargs.get("name") == "codevanta-abandonment-report":
            if failure_mode == "construct":
                raise RuntimeError("can't create new thread")
            return _UnstartableThread()
        return real_thread(*args, **kwargs)  # type: ignore[arg-type]

    try:
        with (
            patch.object(
                timeout_module.threading, "Thread", side_effect=_thread_factory
            ),
            pytest.raises(RetryableJobError) as caught,
        ):
            run_handler_with_timeout(
                handler,
                _context(),
                timeout_seconds=0.02,
                monotonic=_scripted_clock(0.0, 0.0),
                on_abandoned=abandoned,
            )
    finally:
        release.set()

    assert caught.value.code == EXECUTION_TIMEOUT_ERROR_CODE
    assert caught.value.message == EXECUTION_TIMEOUT_ERROR_MESSAGE
    assert started.is_set()
    assert abandoned.reports == []
    assert finished.wait(timeout=_TEST_EVENT_TIMEOUT)


def test_abandonment_callback_blocking_does_not_block_timeout_caller() -> None:
    release = threading.Event()
    started = threading.Event()
    finished = threading.Event()
    handler = _BlockingHandler(release=release, started=started, finished=finished)
    callback_started = threading.Event()
    callback_done = threading.Event()
    release_callback = threading.Event()
    calls: list[AbandonedExecution] = []

    def _blocking_callback(report: AbandonedExecution) -> None:
        callback_started.set()
        try:
            if not release_callback.wait(timeout=_TEST_EVENT_TIMEOUT):
                raise AssertionError(
                    "abandonment callback was never released by the test"
                )
            calls.append(report)
        finally:
            callback_done.set()

    try:
        began = time.monotonic()
        with pytest.raises(RetryableJobError) as caught:
            run_handler_with_timeout(
                handler,
                _context(),
                timeout_seconds=0.02,
                monotonic=_scripted_clock(0.0, 0.0),
                on_abandoned=_blocking_callback,
            )
        elapsed = time.monotonic() - began
    finally:
        release.set()
        release_callback.set()

    assert caught.value.code == EXECUTION_TIMEOUT_ERROR_CODE
    assert elapsed < 2.0
    assert callback_started.wait(timeout=_TEST_EVENT_TIMEOUT)
    assert callback_done.wait(timeout=_TEST_EVENT_TIMEOUT)
    assert finished.wait(timeout=_TEST_EVENT_TIMEOUT)
    assert len(calls) == 1


def test_abandonment_is_reported_at_most_once() -> None:
    release = threading.Event()
    started = threading.Event()
    finished = threading.Event()
    handler = _BlockingHandler(release=release, started=started, finished=finished)
    abandoned = _AbandonmentRecorder()

    try:
        with pytest.raises(RetryableJobError):
            run_handler_with_timeout(
                handler,
                _context(),
                timeout_seconds=0.02,
                monotonic=_scripted_clock(0.0, 0.0),
                on_abandoned=abandoned,
            )
    finally:
        release.set()

    abandoned.wait_for_report()
    assert finished.wait(timeout=_TEST_EVENT_TIMEOUT)

    deadline = time.monotonic() + _TEST_EVENT_TIMEOUT
    while (
        any(
            thread.name == "codevanta-abandonment-report" and thread.is_alive()
            for thread in threading.enumerate()
        )
        and time.monotonic() < deadline
    ):
        time.sleep(0.01)

    assert len(abandoned.reports) == 1
    assert abandoned.reports[0] == AbandonedExecution(
        job_id=JOB_ID,
        job_type="analysis_run",
        worker_id="worker-1",
        timeout_seconds=0.02,
    )


def test_abandoned_execution_report_is_frozen_and_contains_only_safe_fields() -> None:
    report = AbandonedExecution(
        job_id=JOB_ID,
        job_type="analysis_run",
        worker_id="worker-1",
        timeout_seconds=1.5,
    )

    assert [field.name for field in fields(AbandonedExecution)] == [
        "job_id",
        "job_type",
        "worker_id",
        "timeout_seconds",
    ]
    with pytest.raises(FrozenInstanceError):
        report.job_id = "changed"  # type: ignore[misc]


def test_timeout_source_uses_daemon_thread_without_executor_or_asyncio() -> None:
    source = _TIMEOUT_SOURCE.read_text(encoding="utf-8-sig")
    tree = ast.parse(source)

    assert "ThreadPoolExecutor" not in source
    assert "asyncio" not in source
    assert "daemon=True" in source
    assert ".join(" not in source
    assert "threading.Thread" in source
    assert "concurrent.futures" in source
    assert "codevanta-abandonment-report" in source

    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported <= {
        "__future__",
        "math",
        "threading",
        "time",
        "collections",
        "concurrent",
        "dataclasses",
        "typing",
        "app",
    }


def test_timeout_wrapper_does_not_touch_persistence_services() -> None:
    handler = _ResultHandler()

    with (
        patch("app.worker.failure_service.fail_executable_job") as fail_spy,
        patch("app.worker.completion_service.complete_executable_job") as complete_spy,
    ):
        result = run_handler_with_timeout(
            handler,
            _context(),
            timeout_seconds=5.0,
            monotonic=_scripted_clock(100.0, 101.0),
        )

    assert result.outcome == JobOutcome.SUCCEEDED
    assert fail_spy.call_count == 0
    assert complete_spy.call_count == 0


def test_timeout_failure_request_reuses_contract_validators() -> None:
    context = _context()
    request = build_timeout_failure_request(context, now=NOW)

    assert request.job_id == JOB_ID
    assert request.job_type == "analysis_run"
    assert request.lease_token == LEASE_TOKEN
    assert request.now == NOW
    assert request.failure_class == JobFailureClass.RETRYABLE
    assert request.error_code == EXECUTION_TIMEOUT_ERROR_CODE
    assert request.error_message == EXECUTION_TIMEOUT_ERROR_MESSAGE

    with pytest.raises(ValueError):
        build_timeout_failure_request(context, now=datetime(2026, 1, 1, tzinfo=UTC))
    with pytest.raises(ValueError):
        build_timeout_failure_request(context, now=NOW + timedelta(microseconds=1))
    with pytest.raises(ValueError):
        build_timeout_failure_request(object(), now=NOW)  # type: ignore[arg-type]


def test_timeout_failure_integration_records_retryable_failure(
    engine, db: Session
) -> None:
    _seed_job(engine, _make_job(attempts=1, max_attempts=3))
    context = _context()
    release = threading.Event()
    started = threading.Event()
    finished = threading.Event()
    handler = _BlockingHandler(release=release, started=started, finished=finished)

    try:
        with pytest.raises(RetryableJobError) as caught:
            run_handler_with_timeout(
                handler,
                context,
                timeout_seconds=0.02,
                monotonic=_scripted_clock(0.0, 0.0),
            )
    finally:
        release.set()

    request = build_timeout_failure_request(context, now=NOW)
    assert request.error_code == caught.value.code
    assert request.error_message == caught.value.message

    statements: list[str] = []

    def _before_cursor_execute(
        _conn, _cursor, statement, _params, _context, _many
    ) -> None:
        sql = str(statement).lstrip().upper()
        if sql.startswith(("UPDATE", "INSERT", "DELETE")):
            statements.append(sql)

    event.listen(engine, "before_cursor_execute", _before_cursor_execute)
    try:
        with (
            patch.object(db, "commit") as commit_spy,
            patch.object(db, "rollback") as rollback_spy,
            patch.object(db, "flush") as flush_spy,
            patch.object(db, "close") as close_spy,
        ):
            status = fail_executable_job(db, request)
            assert _row_state(db, JOB_ID)["status"] == JOB_STATUS_FAILED
    finally:
        event.remove(engine, "before_cursor_execute", _before_cursor_execute)

    db.commit()
    assert status == JOB_STATUS_FAILED
    assert commit_spy.call_count == 0
    assert rollback_spy.call_count == 0
    assert flush_spy.call_count == 0
    assert close_spy.call_count == 0
    assert len(statements) == 1 and statements[0].startswith("UPDATE JOBS")

    row = _row_state(db, JOB_ID)
    assert row["status"] == JOB_STATUS_FAILED
    assert row["error_code"] == EXECUTION_TIMEOUT_ERROR_CODE
    assert row["last_error"] == EXECUTION_TIMEOUT_ERROR_MESSAGE
    assert row["attempts"] == 1
    assert row["max_attempts"] == 3
    assert row["lease_token"] is None
    assert row["lease_expires_at"] is None
    assert row["worker_heartbeat_at"] is None
    assert finished.wait(timeout=_TEST_EVENT_TIMEOUT)


@pytest.mark.parametrize(
    ("attempts", "max_attempts", "expected_status"),
    [
        (1, 3, JOB_STATUS_FAILED),
        (2, 3, JOB_STATUS_FAILED),
        (3, 3, JOB_STATUS_EXHAUSTED),
        (1, 1, JOB_STATUS_EXHAUSTED),
    ],
)
def test_timeout_failure_respects_persisted_attempt_budget(
    engine,
    db: Session,
    attempts: int,
    max_attempts: int,
    expected_status: str,
) -> None:
    _seed_job(engine, _make_job(attempts=attempts, max_attempts=max_attempts))
    request = build_timeout_failure_request(_context(), now=NOW)

    assert fail_executable_job(db, request) == expected_status
    db.commit()

    row = _row_state(db, JOB_ID)
    assert row["status"] == expected_status
    assert row["attempts"] == attempts
    assert row["max_attempts"] == max_attempts
    assert row["error_code"] == EXECUTION_TIMEOUT_ERROR_CODE


@pytest.mark.parametrize(
    ("lease_token", "lease_expires_at"),
    [
        (LEASE_TOKEN, NOW),
        (OLD_TOKEN, LEASE_EXPIRY),
        (None, LEASE_EXPIRY),
    ],
)
def test_timeout_failure_propagates_lease_loss(
    engine,
    db: Session,
    lease_token: str | None,
    lease_expires_at: datetime,
) -> None:
    _seed_job(
        engine, _make_job(lease_token=lease_token, lease_expires_at=lease_expires_at)
    )
    request = build_timeout_failure_request(_context(), now=NOW)

    with (
        patch.object(db, "commit") as commit_spy,
        patch.object(db, "rollback") as rollback_spy,
        patch.object(db, "flush") as flush_spy,
        patch.object(db, "close") as close_spy,
        pytest.raises(LeaseLostError),
    ):
        fail_executable_job(db, request)
    db.rollback()

    assert commit_spy.call_count == 0
    assert rollback_spy.call_count == 0
    assert flush_spy.call_count == 0
    assert close_spy.call_count == 0
    row = _row_state(db, JOB_ID)
    assert row["status"] == JOB_STATUS_RUNNING
    assert row["lease_token"] == lease_token
    assert row["lease_expires_at"] == lease_expires_at
    assert row["error_code"] is None
