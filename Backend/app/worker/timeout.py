"""Best-effort execution timeout handling for synchronous worker handlers.

This module enforces a bounded wall-clock budget around one synchronous
``JobHandler.run(context)`` call, after the caller has committed the claim and
before terminal lifecycle persistence. It is deliberately database-free: the
caller owns the transaction, the lease token, and the choice to persist the
resulting safe failure.

The handler runs on a dedicated daemon ``threading.Thread`` and returns its
result or exception through a ``concurrent.futures.Future``. Python cannot
forcibly terminate an arbitrary running thread, so this timeout is best-effort:
on expiry the execution is **abandoned**, not killed. The thread may continue
running in the background until it finishes. Its late result or exception is
discarded and can never trigger additional persistence; lease-token fencing on
the terminal write prevents a late handler write from corrupting job state.

Timeouts raise the existing :class:`RetryableJobError` with code
``execution_timeout`` and a fixed safe message. No new exception class, job
status, configuration field, or persistence service is introduced here.
"""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from typing import NoReturn

from app.worker.contracts import (
    JobExecutionContext,
    JobExecutionResult,
    JobFailureClass,
)
from app.worker.errors import RetryableJobError
from app.worker.lease import ValidatedFailureRequest, validate_failure_request

EXECUTION_TIMEOUT_ERROR_CODE = "execution_timeout"
EXECUTION_TIMEOUT_ERROR_MESSAGE = "Job execution timed out."

_HANDLER_THREAD_NAME = "codevanta-job-handler"
_ABANDONMENT_REPORT_THREAD_NAME = "codevanta-abandonment-report"
_MISSING = object()


def _invalid(message: str) -> NoReturn:
    """Raise a fixed contract error with suppressed implicit chaining."""

    raise ValueError(message) from None


def _validate_finite_positive_number(value: object, *, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _invalid(f"{name} must be a finite positive number")
    try:
        number = float(value)
    except (OverflowError, TypeError, ValueError):
        _invalid(f"{name} must be a finite positive number")
    if not math.isfinite(number) or number <= 0:
        _invalid(f"{name} must be a finite positive number")
    return number


def validate_timeout_seconds(value: object, *, lease_seconds: object) -> float:
    """Return a finite positive timeout strictly below the lease duration.

    A timeout at or above ``WORKER_LEASE_SECONDS`` could let the lease expire
    before the timeout fires, so it fails closed before any work begins.
    """

    seconds = _validate_finite_positive_number(value, name="timeout_seconds")
    lease = _validate_finite_positive_number(lease_seconds, name="WORKER_LEASE_SECONDS")
    if seconds >= lease:
        _invalid("timeout_seconds must be strictly less than WORKER_LEASE_SECONDS")
    return seconds


def _validate_clock(clock: object) -> Callable[[], float]:
    if not callable(clock):
        _invalid("monotonic must be callable")
    return clock


def _clock_value(clock: Callable[[], float]) -> float:
    value = clock()
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _invalid("monotonic must return a finite number")
    try:
        number = float(value)
    except (OverflowError, TypeError, ValueError):
        _invalid("monotonic must return a finite number")
    if not math.isfinite(number):
        _invalid("monotonic must return a finite number")
    return number


def _validate_handler(handler: object, *, job_type: str) -> Callable[..., object]:
    if isinstance(handler, type):
        _invalid("handler must be an instance, not a class")
    declared_type = getattr(handler, "job_type", _MISSING)
    if type(declared_type) is not str or declared_type != job_type:
        _invalid("handler job_type must match the claimed job")
    run = getattr(handler, "run", _MISSING)
    if run is _MISSING or not callable(run):
        _invalid("handler must expose a callable run")
    return run


@dataclass(frozen=True, slots=True)
class AbandonedExecution:
    """Safe metadata for one handler invocation left running after timeout.

    This value never carries a handler result, exception, payload, or session.
    The underlying daemon thread is abandoned, not terminated, so callers must
    treat any subsequent write from that execution as untrusted and fenced.
    """

    job_id: str
    job_type: str
    worker_id: str
    timeout_seconds: float


def run_handler_with_timeout(
    handler: object,
    context: JobExecutionContext,
    *,
    timeout_seconds: object,
    monotonic: Callable[[], float] = time.monotonic,
    on_abandoned: Callable[[AbandonedExecution], None] | None = None,
    event_factory: Callable[[], threading.Event] = threading.Event,
) -> JobExecutionResult:
    """Run one synchronous handler with a bounded, best-effort wall-clock budget.

    Any input or contract violation fails closed before the handler thread is
    started. A handler result received before the deadline is returned
    unchanged; a handler exception raised before the deadline propagates with
    its original identity, even when it is a ``TimeoutError``. On expiry
    :class:`RetryableJobError` with code ``execution_timeout`` is raised and
    ``on_abandoned`` receives safe metadata at most once on a separate daemon
    reporting thread, best-effort. No thread is joined and no claim is made
    that a running synchronous operation has been terminated.
    """

    if not isinstance(context, JobExecutionContext):
        _invalid("context must be a JobExecutionContext")
    if on_abandoned is not None and not callable(on_abandoned):
        _invalid("on_abandoned must be callable or None")
    if not callable(event_factory):
        _invalid("event_factory must be callable")
    clock = _validate_clock(monotonic)
    run = _validate_handler(handler, job_type=context.job.job_type)
    bounded_seconds = validate_timeout_seconds(
        timeout_seconds,
        lease_seconds=context.settings.WORKER_LEASE_SECONDS,
    )

    deadline = _clock_value(clock) + bounded_seconds
    report = AbandonedExecution(
        job_id=context.job.job_id,
        job_type=context.job.job_type,
        worker_id=context.worker_id,
        timeout_seconds=bounded_seconds,
    )

    report_started = False

    def _abandon() -> NoReturn:
        nonlocal report_started
        if on_abandoned is not None and not report_started:
            report_started = True

            def _report() -> None:
                try:
                    on_abandoned(report)
                except Exception:  # noqa: BLE001, S110 - best-effort reporting must not escape
                    pass

            try:
                threading.Thread(
                    target=_report,
                    name=_ABANDONMENT_REPORT_THREAD_NAME,
                    daemon=True,
                ).start()
            except Exception:  # noqa: BLE001, S110 - reporting must not replace timeout
                pass
        raise RetryableJobError(
            EXECUTION_TIMEOUT_ERROR_MESSAGE,
            code=EXECUTION_TIMEOUT_ERROR_CODE,
        ) from None

    if deadline - _clock_value(clock) <= 0:
        _abandon()

    future: Future[object] = Future()
    state_lock = threading.Lock()
    timed_out = False
    done = event_factory()

    def _complete(setter: Callable[[object], None], value: object) -> None:
        with state_lock:
            if timed_out:
                return
            setter(value)
            done.set()

    def _work() -> None:
        try:
            result = run(context)
        except BaseException as exc:  # noqa: BLE001 - capture any sync failure in the carrier
            _complete(future.set_exception, exc)
        else:
            _complete(future.set_result, result)

    thread = threading.Thread(target=_work, name=_HANDLER_THREAD_NAME, daemon=True)
    thread.start()

    def _remaining_wait_budget() -> float:
        nonlocal timed_out
        remaining = deadline - _clock_value(clock)
        if remaining <= 0:
            with state_lock:
                timed_out = True
            _abandon()
        return remaining

    # Recalculate against the absolute deadline immediately after starting the
    # handler thread and immediately before waiting, so all consumed time is
    # charged to the budget and Event.wait never receives a negative timeout.
    _remaining_wait_budget()
    remaining = _remaining_wait_budget()

    # ``Event.wait`` reports deadline expiry unambiguously; ``Future.result``
    # cannot confuse a wait expiry with a handler-raised ``TimeoutError``.
    if not done.wait(timeout=remaining):
        with state_lock:
            timed_out = True
        _abandon()

    # The event is set only after the carrier has been settled under the same
    # lock, so this call never waits and propagates handler exceptions verbatim.
    result = future.result()

    if not isinstance(result, JobExecutionResult):
        _invalid("handler must return a JobExecutionResult")
    return result


def build_timeout_failure_request(
    context: JobExecutionContext,
    *,
    now: object,
) -> ValidatedFailureRequest:
    """Build the validated lease-owned failure request for one timeout.

    ``now`` is caller-supplied; this function never reads a wall clock or
    mutates a session. The caller persists the returned request with
    ``fail_executable_job`` in its own transaction.
    """

    if not isinstance(context, JobExecutionContext):
        _invalid("context must be a JobExecutionContext")
    return validate_failure_request(
        job_id=context.job.job_id,
        job_type=context.job.job_type,
        lease_token=context.job.lease_token,
        now=now,
        failure_class=JobFailureClass.RETRYABLE,
        error_code=EXECUTION_TIMEOUT_ERROR_CODE,
        error_message=EXECUTION_TIMEOUT_ERROR_MESSAGE,
    )


__all__ = [
    "EXECUTION_TIMEOUT_ERROR_CODE",
    "EXECUTION_TIMEOUT_ERROR_MESSAGE",
    "AbandonedExecution",
    "build_timeout_failure_request",
    "run_handler_with_timeout",
    "validate_timeout_seconds",
]
