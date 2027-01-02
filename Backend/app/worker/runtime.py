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
- Expired-lease recovery and in-flight heartbeat renewal run in short
  transactions of their own, never inside a handler's session or transaction.
"""

from __future__ import annotations

import os
import signal
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime

from sqlalchemy.engine import Engine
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
from app.worker.heartbeat_service import heartbeat_executable_job
from app.worker.lease import (
    validate_completion_request,
    validate_failure_request,
    validate_heartbeat_request,
)
from app.worker.logging import log_worker_event
from app.worker.recovery_service import (
    discover_expired_executable_leases,
    recover_expired_executable_job,
    validate_recovery_request,
)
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


class _JobHeartbeatController:
    """Run per-job lease heartbeats in short transactions while a handler runs."""

    def __init__(
        self,
        *,
        job: ClaimedJob,
        session_factory: Callable[[], Session],
        clock: Callable[[], datetime],
        monotonic: Callable[[], float],
        sleep: Callable[[float], None],
        lease_seconds: int,
        event_logger: Callable[..., None],
        worker_id: str,
        interval_seconds: float | None = None,
    ) -> None:
        self._job = job
        self._session_factory = session_factory
        self._clock = clock
        self._monotonic = monotonic
        self._sleep = sleep
        self._lease_seconds = lease_seconds
        self._event_logger = event_logger
        self._worker_id = worker_id
        self._stop_event = threading.Event()
        self._thread = threading.Thread(
            target=self._run,
            name=f"job-heartbeat-{job.job_id}",
            daemon=True,
        )
        if interval_seconds is None:
            # Deterministic, bounded default: renew several times per lease while
            # staying below the lease window and avoiding busy loops.
            interval_seconds = max(1.0, min(5.0, lease_seconds / 3))
        self._interval_seconds = max(0.0, float(interval_seconds))

    def start(self) -> None:
        self._thread.start()

    def stop_and_join(self, timeout: float | None = None) -> None:
        self._stop_event.set()
        self._thread.join(timeout=timeout)

    def _emit(self, **fields: object) -> None:
        try:
            self._event_logger(worker_id=self._worker_id, **fields)
        except (TypeError, ValueError):
            pass

    def _sleep_until_next(self) -> bool:
        deadline = self._monotonic() + self._interval_seconds
        while not self._stop_event.is_set():
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                return True
            self._sleep(min(remaining, _SLEEP_SLICE_SECONDS))
        return False

    def _run(self) -> None:
        while not self._stop_event.is_set():
            if not self._sleep_until_next():
                return
            try:
                request = validate_heartbeat_request(
                    job_id=self._job.job_id,
                    job_type=self._job.job_type,
                    lease_token=self._job.lease_token,
                    now=self._clock(),
                    lease_seconds=self._lease_seconds,
                )
            except (TypeError, ValueError):
                self._emit(
                    event="job.heartbeat_error",
                    job_id=self._job.job_id,
                    job_type=self._job.job_type,
                    outcome="failed",
                    error_code=_PERSISTENCE_ERROR_CODE,
                )
                return
            try:
                with self._session_factory() as session, session.begin():
                    heartbeat_executable_job(session, request)
            except LeaseLostError:
                self._emit(
                    event="job.heartbeat_lease_lost",
                    job_id=self._job.job_id,
                    job_type=self._job.job_type,
                    outcome="lease_lost",
                )
                return
            except _RECOVERABLE_DB_ERRORS:
                self._emit(
                    event="job.heartbeat_error",
                    job_id=self._job.job_id,
                    job_type=self._job.job_type,
                    outcome="failed",
                    error_code=_PERSISTENCE_ERROR_CODE,
                )
                continue
            except Exception:  # noqa: BLE001
                self._emit(
                    event="job.heartbeat_error",
                    job_id=self._job.job_id,
                    job_type=self._job.job_type,
                    outcome="failed",
                    error_code=_UNHANDLED_ERROR_CODE,
                )
                return
            self._emit(
                event="job.heartbeat_renewed",
                job_id=self._job.job_id,
                job_type=self._job.job_type,
            )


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
        heartbeat_session_factory: Callable[[], Session] | None = None,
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
        if heartbeat_session_factory is not None and not callable(
            heartbeat_session_factory
        ):
            raise TypeError("heartbeat_session_factory must be callable")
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
        self._heartbeat_session_factory = heartbeat_session_factory or session_factory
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
        # Heartbeat well inside the lease window, using only existing settings.
        self._heartbeat_interval_seconds = max(
            0.05,
            min(1.0, settings.WORKER_LEASE_SECONDS / 10, settings.WORKER_POLL_INTERVAL_SECONDS),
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

    def _recover_expired_leases(self) -> bool:
        """Recover expired running leases before claiming new work.

        Each candidate is handled in its own short transaction. Stale candidates
        (lost CAS race) are benign. Returns False when a recoverable DB error
        means the pass should stop for this cycle.
        """
        now = self._clock()
        try:
            with self._session_factory() as session, session.begin():
                candidates = discover_expired_executable_leases(session, now=now)
        except _RECOVERABLE_DB_ERRORS:
            self._emit(
                event="worker.poll_error",
                error_code=_PERSISTENCE_ERROR_CODE,
            )
            return False

        for candidate in candidates:
            if self._stop_requested():
                return False
            try:
                request = validate_recovery_request(
                    job_id=candidate.job_id,
                    job_type=candidate.job_type,
                    lease_token=candidate.lease_token,
                    now=now,
                )
            except (TypeError, ValueError):
                continue
            try:
                with self._session_factory() as session, session.begin():
                    recover_expired_executable_job(session, request)
            except LeaseLostError:
                # Another worker/scan won the race or the row changed; benign.
                continue
            except _RECOVERABLE_DB_ERRORS:
                self._emit(
                    event="worker.poll_error",
                    error_code=_PERSISTENCE_ERROR_CODE,
                )
                return False
        return True

    def _run_cycle(self) -> None:
        started = self._monotonic()
        if not self._recover_expired_leases():
            return
        if self._stop_requested():
            return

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

        heartbeat = _JobHeartbeatController(
            job=job,
            session_factory=self._heartbeat_session_factory,
            clock=self._clock,
            monotonic=self._monotonic,
            sleep=self._sleep,
            lease_seconds=self._settings.WORKER_LEASE_SECONDS,
            event_logger=self._event_logger,
            worker_id=self.worker_id,
            interval_seconds=self._heartbeat_interval_seconds,
        )
        heartbeat.start()
        try:
            result = run_handler_with_timeout(
                handler,
                context,
                timeout_seconds=self._timeout_seconds,
                on_abandoned=self._on_abandoned,
            )
        except RetryableJobError as exc:
            outcome_error = exc
        except TerminalJobError as exc:
            outcome_error = exc
        except LeaseLostError:
            outcome_error = "lease_lost"
        except Exception:  # noqa: BLE001 - unexpected handler failures become fixed safe terminal errors
            outcome_error = "unhandled"
        else:
            outcome_error = None
        finally:
            # Stop and join before any completion/failure persistence so a late
            # heartbeat can never race with the terminal ownership write.
            heartbeat.stop_and_join()

        if isinstance(outcome_error, RetryableJobError):
            self._persist_failure(
                job,
                failure_class=JobFailureClass.RETRYABLE,
                error_code=outcome_error.code,
                error_message=outcome_error.message,
                duration_ms=self._elapsed_ms(started),
                timed_out=outcome_error.code == EXECUTION_TIMEOUT_ERROR_CODE,
            )
            return
        if isinstance(outcome_error, TerminalJobError):
            self._persist_failure(
                job,
                failure_class=JobFailureClass.TERMINAL,
                error_code=outcome_error.code,
                error_message=outcome_error.message,
                duration_ms=self._elapsed_ms(started),
            )
            return
        if outcome_error == "lease_lost":
            self._emit(
                event="job.lease_lost",
                job_id=job.job_id,
                job_type=job.job_type,
                outcome="lease_lost",
                duration_ms=self._elapsed_ms(started),
            )
            return
        if outcome_error == "unhandled":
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


def _dispose_owned_engines(engines: list[Engine]) -> None:
    """Dispose only engines created by :func:`run_worker`.

    Every owned engine receives a disposal attempt even if an earlier one
    fails; the first disposal error is re-raised after all attempts so normal
    shutdown never silently swallows cleanup failures. Callers suppress this
    error when an original runtime exception is already in flight.
    """

    first_error: Exception | None = None
    for owned_engine in engines:
        try:
            owned_engine.dispose()
        except Exception as exc:  # noqa: BLE001 - attempt disposal of all remaining engines
            if first_error is None:
                first_error = exc
    if first_error is not None:
        raise first_error


def run_worker(
    *,
    registry: HandlerRegistry,
    settings: Settings | None = None,
    session_factory: Callable[[], Session] | None = None,
    heartbeat_session_factory: Callable[[], Session] | None = None,
    install_signal_handlers: bool = True,
    **runtime_kwargs: object,
) -> None:
    """Bootstrap and run the minimal worker runtime."""
    if settings is None:
        from app.core.config import settings as configured_settings

        settings = configured_settings

    # Keep explicit references to engines created here; caller-injected session
    # factories and the API engine are never disposed by the worker.
    owned_engines: list[Engine] = []
    restore_signal_handlers: Callable[[], None] = lambda: None
    try:
        try:
            if session_factory is None:
                from app.database.connection import create_worker_engine
                from app.database.session import create_worker_session_factory

                worker_engine = create_worker_engine(settings)
                owned_engines.append(worker_engine)
                session_factory = create_worker_session_factory(worker_engine)

            if heartbeat_session_factory is None:
                if owned_engines:
                    from app.database.connection import create_heartbeat_engine
                    from app.database.session import create_heartbeat_session_factory

                    heartbeat_engine = create_heartbeat_engine(settings)
                    owned_engines.append(heartbeat_engine)
                    heartbeat_session_factory = create_heartbeat_session_factory(
                        heartbeat_engine
                    )
                else:
                    heartbeat_session_factory = session_factory

            runtime = WorkerRuntime(
                settings=settings,
                registry=registry,
                session_factory=session_factory,
                heartbeat_session_factory=heartbeat_session_factory,
                **runtime_kwargs,
            )
            restore_signal_handlers = (
                _install_signal_handlers(runtime)
                if install_signal_handlers
                else lambda: None
            )
            runtime.run()
        except BaseException:
            # Cleanup must never mask the original runtime failure.
            with suppress(Exception):
                _dispose_owned_engines(owned_engines)
            raise
        _dispose_owned_engines(owned_engines)
    finally:
        restore_signal_handlers()


__all__ = ["WorkerRuntime", "run_worker", "utc_second_precision_now"]
