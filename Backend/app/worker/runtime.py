"""Minimal single-process worker runtime for executable jobs.

This module owns the poll loop and short-lived database transactions around
discovery/claiming and terminal persistence. It delegates all SQL to the
existing worker services and never holds a database session while a handler
executes.

Transaction ownership
---------------------
- Claiming runs in one short transaction committed before any handler runs.
- Handler execution has no session; handlers receive a session factory and
  their validated :class:`JobExecutionContext`.
- Completion/failure persistence runs in a separate short transaction with
  the claimed lease token, so lease fencing is preserved even when a handler
  finishes late after a timeout or shutdown.
"""

from __future__ import annotations

import os
import signal
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.job_lifecycle import JOB_STATUS_EXHAUSTED
from app.worker.claim import validate_claim_request
from app.worker.claim_service import claim_executable_jobs
from app.worker.completion_service import complete_executable_job
from app.worker.contracts import (
    ClaimedJob,
    JobExecutionContext,
    JobExecutionResult,
    JobFailureClass,
    JobOutcome,
)
from app.worker.errors import LeaseLostError, RetryableJobError, TerminalJobError
from app.worker.failure_service import fail_executable_job
from app.worker.lease import validate_completion_request, validate_failure_request
from app.worker.logging import log_worker_event
from app.worker.registry import HandlerRegistry, HandlerRegistryError
from app.worker.shutdown import ShutdownCoordinator
from app.worker.timeout import (
    EXECUTION_TIMEOUT_ERROR_CODE,
    AbandonedExecution,
    run_handler_with_timeout,
    validate_timeout_seconds,
)

_HANDLER_UNAVAILABLE_CODE = "handler_unavailable"
_HANDLER_UNAVAILABLE_MESSAGE = "No handler registered for this job type."
_UNHANDLED_ERROR_CODE = "handler_error"
_UNHANDLED_ERROR_MESSAGE = "Job execution failed."
_PERSISTENCE_ERROR_CODE = "persistence_unavailable"
_SLEEP_SLICE_SECONDS = 0.1
_MVP_CLAIM_LIMIT = 1
_RECOVERABLE_DB_ERRORS = (
    OperationalError,
    InterfaceError,
    SQLAlchemyTimeoutError,
)


class _ClaimCancelledByShutdown(Exception):
    """Internal signal to roll back a claim when shutdown starts mid-cycle."""


def utc_second_precision_now() -> datetime:
    """Return a naive UTC timestamp with MySQL-compatible second precision."""
    return datetime.now(UTC).replace(tzinfo=None, microsecond=0)


def _resolve_worker_id(settings: Settings) -> str:
    if settings.WORKER_ID:
        return settings.WORKER_ID
    return f"codevanta-worker-{os.getpid()}"


class WorkerRuntime:
    """Run one poll/claim/execute/persist cycle at a time."""

    def __init__(
        self,
        *,
        settings: Settings,
        registry: HandlerRegistry,
        session_factory: Callable[[], Session],
        shutdown: ShutdownCoordinator | None = None,
        clock: Callable[[], datetime] = utc_second_precision_now,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        stop_check: Callable[[], bool] | None = None,
        event_logger: Callable[..., None] = log_worker_event,
        claim_limit: int = _MVP_CLAIM_LIMIT,
    ) -> None:
        if not isinstance(settings, Settings):
            raise TypeError("settings must be a Settings instance")
        if not isinstance(registry, HandlerRegistry):
            raise TypeError("registry must be a HandlerRegistry")
        if not callable(session_factory):
            raise TypeError("session_factory must be callable")
        if not callable(clock):
            raise TypeError("clock must be callable")
        if not callable(monotonic):
            raise TypeError("monotonic must be callable")
        if not callable(sleep):
            raise TypeError("sleep must be callable")
        if stop_check is not None and not callable(stop_check):
            raise TypeError("stop_check must be callable or None")
        if not callable(event_logger):
            raise TypeError("event_logger must be callable")
        if isinstance(claim_limit, bool) or claim_limit != _MVP_CLAIM_LIMIT:
            raise ValueError("claim_limit must be 1 for the MVP worker runtime")

        self._settings = settings
        self._registry = registry
        self._session_factory = session_factory
        self._clock = clock
        self._monotonic = monotonic
        self._sleep = sleep
        self._stop_check = stop_check
        self._event_logger = event_logger
        self._claim_limit = claim_limit
        self._stop_event = threading.Event()
        self._shutdown = shutdown or ShutdownCoordinator(monotonic=monotonic)
        self.worker_id = _resolve_worker_id(settings)

        # Leave at least one second of lease headroom for terminal persistence.
        # validate_timeout_seconds also rejects lease durations <= 1 second.
        self._timeout_seconds = validate_timeout_seconds(
            settings.WORKER_LEASE_SECONDS - 1,
            lease_seconds=settings.WORKER_LEASE_SECONDS,
        )

    def request_shutdown(self) -> None:
        """Stop claiming new work and drain admitted operations within grace."""
        self._stop_event.set()
        self._shutdown.request_shutdown()

    def wait_for_shutdown(self) -> bool:
        """Close admission and wait up to WORKER_SHUTDOWN_GRACE_SECONDS to drain.

        Call this from a thread other than the worker loop thread; calling it
        from the loop thread would wait on its own active slot and deadlock.
        Returns True when all admitted operations finish before the grace
        deadline, False when the deadline expires.
        """
        self.request_shutdown()
        return self._shutdown.wait_for_active(
            self._settings.WORKER_SHUTDOWN_GRACE_SECONDS
        )

    def run(self) -> None:
        """Run the poll loop until shutdown, keeping one active slot per cycle."""
        started = self._monotonic()
        self._emit(event="worker.started")
        try:
            while not self._stop_requested():
                if not self._shutdown.try_acquire():
                    break
                try:
                    if self._stop_requested():
                        break
                    self._run_cycle()
                finally:
                    self._shutdown.release()

                if self._stop_requested():
                    break
                self._sleep_until_next_poll()
        finally:
            # Never wait_for_active() on our own slot from the loop thread.
            # External shutdown coordinators use wait_for_shutdown() instead.
            self.request_shutdown()
            self._emit(
                event="worker.shutdown",
                outcome="shutdown",
                duration_ms=self._elapsed_ms(started),
            )

    def _stop_requested(self) -> bool:
        if self._stop_event.is_set():
            return True
        if self._stop_check is not None and self._stop_check():
            self._stop_event.set()
            return True
        return False

    def _sleep_until_next_poll(self) -> None:
        deadline = self._monotonic() + self._settings.WORKER_POLL_INTERVAL_SECONDS
        while not self._stop_requested():
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                return
            self._sleep(min(remaining, _SLEEP_SLICE_SECONDS))

    def _elapsed_ms(self, started: float) -> float:
        return max(0.0, (self._monotonic() - started) * 1000)

    def _emit(
        self,
        *,
        event: str,
        duration_ms: float | None = None,
        **fields: object,
    ) -> None:
        """Emit a validated worker event without letting logging break work."""
        try:
            self._event_logger(
                event=event,
                worker_id=self.worker_id,
                duration_ms=duration_ms,
                **fields,
            )
        except (TypeError, ValueError):
            pass

    def _run_cycle(self) -> None:
        started = self._monotonic()
        request = validate_claim_request(
            now=self._clock(),
            worker_id=self.worker_id,
            lease_seconds=self._settings.WORKER_LEASE_SECONDS,
            limit=self._claim_limit,
            job_type=None,
        )
        try:
            with self._session_factory() as session, session.begin():
                if self._stop_requested():
                    return
                claimed = claim_executable_jobs(session, request)
                if self._stop_requested():
                    # Roll back the claim so shutdown never strands a running row.
                    raise _ClaimCancelledByShutdown
        except _ClaimCancelledByShutdown:
            return
        except _RECOVERABLE_DB_ERRORS:
            self._emit(
                event="worker.poll_error",
                error_code=_PERSISTENCE_ERROR_CODE,
                duration_ms=self._elapsed_ms(started),
            )
            return

        if not claimed:
            self._emit(
                event="worker.poll_empty",
                duration_ms=self._elapsed_ms(started),
            )
            return

        if self._stop_requested():
            return

        for job in claimed:
            if self._stop_requested():
                break
            self._process_job(job)

    def _process_job(self, job: ClaimedJob) -> None:
        started = self._monotonic()
        context = JobExecutionContext(
            job=job,
            worker_id=self.worker_id,
            settings=self._settings,
            clock=self._clock,
            session_factory=self._session_factory,
        )
        self._emit(
            event="job.started",
            job_id=job.job_id,
            job_type=job.job_type,
            outcome="started",
        )

        try:
            handler = self._registry.get_handler(job.job_type)
        except HandlerRegistryError:
            self._persist_failure(
                job,
                failure_class=JobFailureClass.TERMINAL,
                error_code=_HANDLER_UNAVAILABLE_CODE,
                error_message=_HANDLER_UNAVAILABLE_MESSAGE,
                duration_ms=self._elapsed_ms(started),
            )
            return

        try:
            result = run_handler_with_timeout(
                handler,
                context,
                timeout_seconds=self._timeout_seconds,
                on_abandoned=self._on_abandoned,
            )
        except RetryableJobError as exc:
            self._persist_failure(
                job,
                failure_class=JobFailureClass.RETRYABLE,
                error_code=exc.code,
                error_message=exc.message,
                duration_ms=self._elapsed_ms(started),
                timed_out=exc.code == EXECUTION_TIMEOUT_ERROR_CODE,
            )
            return
        except TerminalJobError as exc:
            self._persist_failure(
                job,
                failure_class=JobFailureClass.TERMINAL,
                error_code=exc.code,
                error_message=exc.message,
                duration_ms=self._elapsed_ms(started),
            )
            return
        except LeaseLostError:
            self._emit(
                event="job.lease_lost",
                job_id=job.job_id,
                job_type=job.job_type,
                outcome="lease_lost",
                duration_ms=self._elapsed_ms(started),
            )
            return
        except Exception:  # noqa: BLE001 - unexpected handler failures become fixed safe terminal errors
            self._persist_failure(
                job,
                failure_class=JobFailureClass.TERMINAL,
                error_code=_UNHANDLED_ERROR_CODE,
                error_message=_UNHANDLED_ERROR_MESSAGE,
                duration_ms=self._elapsed_ms(started),
            )
            return

        self._persist_result(job, result, self._elapsed_ms(started))

    def _on_abandoned(self, info: AbandonedExecution) -> None:
        self._emit(
            event="job.abandoned",
            job_id=info.job_id,
            job_type=info.job_type,
            error_code=EXECUTION_TIMEOUT_ERROR_CODE,
        )

    def _persist_result(
        self,
        job: ClaimedJob,
        result: JobExecutionResult,
        duration_ms: float,
    ) -> None:
        if result.outcome is JobOutcome.SUCCEEDED:
            self._persist_completion(job, duration_ms)
            return

        failure_class = result.failure_class
        error_code = result.error_code
        error_message = result.error_message
        if failure_class is None or error_code is None or error_message is None:
            self._persist_failure(
                job,
                failure_class=JobFailureClass.TERMINAL,
                error_code=_UNHANDLED_ERROR_CODE,
                error_message=_UNHANDLED_ERROR_MESSAGE,
                duration_ms=duration_ms,
            )
            return

        self._persist_failure(
            job,
            failure_class=failure_class,
            error_code=error_code,
            error_message=error_message,
            duration_ms=duration_ms,
        )

    def _persist_completion(self, job: ClaimedJob, duration_ms: float) -> None:
        request = validate_completion_request(
            job_id=job.job_id,
            job_type=job.job_type,
            lease_token=job.lease_token,
            now=self._clock(),
        )
        try:
            with self._session_factory() as session, session.begin():
                complete_executable_job(session, request)
        except LeaseLostError:
            self._emit(
                event="job.lease_lost",
                job_id=job.job_id,
                job_type=job.job_type,
                outcome="lease_lost",
                duration_ms=duration_ms,
            )
            return
        except _RECOVERABLE_DB_ERRORS:
            # No success is claimed and no stale lease token is retried; the
            # job remains owned by its lease until recovery.
            self._emit(
                event="job.persistence_error",
                job_id=job.job_id,
                job_type=job.job_type,
                error_code=_PERSISTENCE_ERROR_CODE,
                duration_ms=duration_ms,
            )
            return

        self._emit(
            event="job.succeeded",
            job_id=job.job_id,
            job_type=job.job_type,
            outcome="succeeded",
            duration_ms=duration_ms,
        )

    def _persist_failure(
        self,
        job: ClaimedJob,
        *,
        failure_class: JobFailureClass,
        error_code: str,
        error_message: str,
        duration_ms: float,
        timed_out: bool = False,
    ) -> None:
        request = validate_failure_request(
            job_id=job.job_id,
            job_type=job.job_type,
            lease_token=job.lease_token,
            now=self._clock(),
            failure_class=failure_class,
            error_code=error_code,
            error_message=error_message,
        )
        try:
            with self._session_factory() as session, session.begin():
                status = fail_executable_job(session, request)
        except LeaseLostError:
            self._emit(
                event="job.lease_lost",
                job_id=job.job_id,
                job_type=job.job_type,
                outcome="lease_lost",
                duration_ms=duration_ms,
            )
            return
        except _RECOVERABLE_DB_ERRORS:
            self._emit(
                event="job.persistence_error",
                job_id=job.job_id,
                job_type=job.job_type,
                error_code=_PERSISTENCE_ERROR_CODE,
                duration_ms=duration_ms,
            )
            return

        if status == JOB_STATUS_EXHAUSTED:
            outcome = "exhausted"
        elif timed_out:
            outcome = "timed_out"
        else:
            outcome = "failed"

        self._emit(
            event=f"job.{outcome}",
            job_id=job.job_id,
            job_type=job.job_type,
            outcome=outcome,
            error_code=error_code,
            duration_ms=duration_ms,
        )


def _install_signal_handlers(runtime: WorkerRuntime) -> Callable[[], None]:
    """Install SIGINT/SIGTERM handlers and return a callable that restores them.

    Returns a no-op when called from a non-main thread; signal registration is
    only permitted on the main thread.
    """
    if threading.current_thread() is not threading.main_thread():
        return lambda: None

    signals = (signal.SIGINT, signal.SIGTERM)
    previous = {sig: signal.getsignal(sig) for sig in signals}

    def _handle_signal(signum: int, frame: object) -> None:
        runtime.request_shutdown()

    for sig in signals:
        signal.signal(sig, _handle_signal)

    def _restore() -> None:
        for sig, handler in previous.items():
            signal.signal(sig, handler)

    return _restore


def run_worker(
    *,
    registry: HandlerRegistry,
    settings: Settings | None = None,
    session_factory: Callable[[], Session] | None = None,
    install_signal_handlers: bool = True,
    **runtime_kwargs: object,
) -> None:
    """Bootstrap and run the minimal worker runtime."""
    if settings is None:
        from app.core.config import settings as configured_settings

        settings = configured_settings
    if session_factory is None:
        from app.database.session import SessionLocal

        session_factory = SessionLocal

    runtime = WorkerRuntime(
        settings=settings,
        registry=registry,
        session_factory=session_factory,
        **runtime_kwargs,
    )
    restore_signal_handlers = (
        _install_signal_handlers(runtime) if install_signal_handlers else lambda: None
    )
    try:
        runtime.run()
    finally:
        restore_signal_handlers()


__all__ = ["WorkerRuntime", "run_worker", "utc_second_precision_now"]
