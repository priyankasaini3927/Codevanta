
"""Deterministic tests for graceful worker shutdown coordination."""

from __future__ import annotations

import threading
from unittest.mock import patch

import pytest
from app.worker import shutdown as shutdown_module
from app.worker.shutdown import ShutdownCoordinator

_EVENT_TIMEOUT = 5.0


def _scripted_clock(*values: object):
    if not values:
        raise ValueError("at least one clock reading is required")
    iterator = iter(values)
    last = values[-1]

    def _clock() -> object:
        try:
            return next(iterator)
        except StopIteration:
            return last

    return _clock


def test_shutdown_request_is_idempotent() -> None:
    coordinator = ShutdownCoordinator()

    assert coordinator.request_shutdown() is True
    assert coordinator.request_shutdown() is False


def test_admission_is_rejected_after_shutdown() -> None:
    coordinator = ShutdownCoordinator()

    assert coordinator.try_acquire() is True
    coordinator.request_shutdown()

    assert coordinator.try_acquire() is False
    coordinator.release()

    assert coordinator.wait_for_active(0) is True


def test_active_work_can_be_released_after_shutdown() -> None:
    coordinator = ShutdownCoordinator()

    assert coordinator.try_acquire() is True
    coordinator.request_shutdown()

    coordinator.release()

    assert coordinator.wait_for_active(0) is True


def test_wait_requires_shutdown_request() -> None:
    coordinator = ShutdownCoordinator()

    with pytest.raises(RuntimeError, match="shutdown must be requested"):
        coordinator.wait_for_active(1)


def test_zero_grace_returns_immediately_when_work_is_active() -> None:
    coordinator = ShutdownCoordinator()

    assert coordinator.try_acquire() is True
    coordinator.request_shutdown()

    assert coordinator.wait_for_active(0) is False

    coordinator.release()
    assert coordinator.wait_for_active(0) is True


def test_wait_returns_true_when_no_work_is_active() -> None:
    coordinator = ShutdownCoordinator()
    coordinator.request_shutdown()

    assert coordinator.wait_for_active(30) is True


def test_unmatched_release_is_rejected() -> None:
    coordinator = ShutdownCoordinator()

    with pytest.raises(RuntimeError, match="no active work slot"):
        coordinator.release()


def test_non_callable_monotonic_is_rejected() -> None:
    with pytest.raises(TypeError, match="monotonic"):
        ShutdownCoordinator(monotonic="not-callable")  # type: ignore[arg-type]


@pytest.mark.parametrize("value", [True, False, "1", None])
def test_invalid_grace_types_are_rejected(value: object) -> None:
    coordinator = ShutdownCoordinator()
    coordinator.request_shutdown()

    with pytest.raises(TypeError, match="grace_seconds"):
        coordinator.wait_for_active(value)


@pytest.mark.parametrize(
    "value",
    [
        -1,
        -0.1,
        float("inf"),
        float("-inf"),
        float("nan"),
    ],
)
def test_invalid_grace_numbers_are_rejected(value: object) -> None:
    coordinator = ShutdownCoordinator()
    coordinator.request_shutdown()

    with pytest.raises(ValueError, match="grace_seconds"):
        coordinator.wait_for_active(value)


@pytest.mark.parametrize("value", [True, False, "1", None])
def test_invalid_monotonic_clock_types_are_rejected(value: object) -> None:
    coordinator = ShutdownCoordinator(monotonic=_scripted_clock(value))
    assert coordinator.try_acquire() is True
    coordinator.request_shutdown()

    with pytest.raises(TypeError, match="monotonic clock reading"):
        coordinator.wait_for_active(1)

    coordinator.release()


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_monotonic_clock_readings_are_rejected(value: float) -> None:
    coordinator = ShutdownCoordinator(monotonic=_scripted_clock(value))
    assert coordinator.try_acquire() is True
    coordinator.request_shutdown()

    with pytest.raises(ValueError, match="monotonic clock reading"):
        coordinator.wait_for_active(1)

    coordinator.release()


@pytest.mark.parametrize(
    ("readings", "grace"),
    [
        ((0, 0), 0),
        ((5, 5), 0),
        ((0, 1), 1),
        ((0.0, 2.0), 1.0),
    ],
)
def test_valid_monotonic_clock_readings_are_accepted(
    readings: tuple[float, ...],
    grace: float,
) -> None:
    observed: list[object] = []
    scripted = _scripted_clock(*readings)

    def clock() -> object:
        value = scripted()
        observed.append(value)
        return value

    coordinator = ShutdownCoordinator(monotonic=clock)
    assert coordinator.try_acquire() is True
    coordinator.request_shutdown()

    assert coordinator.wait_for_active(grace) is False
    assert list(observed) == list(readings)

    coordinator.release()


def test_shutdown_waits_until_active_work_is_released() -> None:
    wait_entered = threading.Event()

    class _ObservableCondition(threading.Condition):
        def wait(self, timeout: float | None = None) -> bool:
            wait_entered.set()
            return super().wait(timeout=timeout)

    with patch.object(shutdown_module.threading, "Condition", _ObservableCondition):
        coordinator = ShutdownCoordinator()

    started = threading.Event()
    release_worker = threading.Event()
    finished = threading.Event()
    waiter_started = threading.Event()
    waiter_done = threading.Event()
    result: list[bool] = []
    errors: list[BaseException] = []

    def worker() -> None:
        acquired = False
        try:
            acquired = coordinator.try_acquire() is True
            assert acquired
            started.set()
            assert release_worker.wait(_EVENT_TIMEOUT)
        except BaseException as exc:  # noqa: BLE001 - surface thread failures
            errors.append(exc)
        finally:
            try:
                if acquired:
                    coordinator.release()
            except BaseException as exc:  # noqa: BLE001 - surface release failures
                errors.append(exc)
            finally:
                finished.set()

    def waiter() -> None:
        waiter_started.set()
        try:
            result.append(coordinator.wait_for_active(30))
        except BaseException as exc:  # noqa: BLE001 - surface thread failures
            errors.append(exc)
        finally:
            waiter_done.set()

    thread = threading.Thread(target=worker)
    shutdown_thread = threading.Thread(target=waiter)
    thread.start()

    assert started.wait(_EVENT_TIMEOUT)
    assert coordinator.request_shutdown() is True
    shutdown_thread.start()

    assert waiter_started.wait(_EVENT_TIMEOUT)
    assert wait_entered.wait(_EVENT_TIMEOUT)
    assert not waiter_done.is_set()
    assert not result

    release_worker.set()

    assert waiter_done.wait(_EVENT_TIMEOUT)
    assert finished.wait(_EVENT_TIMEOUT)
    shutdown_thread.join(_EVENT_TIMEOUT)
    thread.join(_EVENT_TIMEOUT)

    assert errors == []
    assert not shutdown_thread.is_alive()
    assert not thread.is_alive()
    assert result == [True]


def test_concurrent_admission_and_shutdown_are_atomic() -> None:
    coordinator = ShutdownCoordinator()
    barrier = threading.Barrier(3)
    results: list[bool] = []
    lock = threading.Lock()

    def attempt_admission() -> None:
        barrier.wait(timeout=_EVENT_TIMEOUT)
        admitted = coordinator.try_acquire()

        with lock:
            results.append(admitted)

        if admitted:
            coordinator.release()

    workers = [
        threading.Thread(target=attempt_admission)
        for _ in range(2)
    ]

    for worker in workers:
        worker.start()

    barrier.wait(timeout=_EVENT_TIMEOUT)
    coordinator.request_shutdown()

    for worker in workers:
        worker.join(_EVENT_TIMEOUT)
        assert not worker.is_alive()

    assert len(results) == 2
    assert all(isinstance(result, bool) for result in results)
    assert coordinator.try_acquire() is False

    # Every operation admitted before shutdown must have been released.
    assert coordinator.wait_for_active(0) is True


def test_admission_race_preserves_pre_admitted_slot_and_rejects_late_admission() -> None:
    coordinator = ShutdownCoordinator()
    assert coordinator.try_acquire() is True
    assert coordinator.try_acquire() is True

    barrier = threading.Barrier(2)
    shutdown_requested = threading.Event()
    results: list[bool] = []

    def attempt_late_admission() -> None:
        barrier.wait(timeout=_EVENT_TIMEOUT)
        assert shutdown_requested.wait(_EVENT_TIMEOUT)
        results.append(coordinator.try_acquire())

    late_thread = threading.Thread(target=attempt_late_admission)
    late_thread.start()

    barrier.wait(timeout=_EVENT_TIMEOUT)
    assert coordinator.request_shutdown() is True
    shutdown_requested.set()
    late_thread.join(_EVENT_TIMEOUT)

    assert results == [False]
    assert not late_thread.is_alive()

    # Already admitted operations can still release their slots.
    coordinator.release()
    assert coordinator.wait_for_active(0) is False

    coordinator.release()
    assert coordinator.wait_for_active(0) is True
    assert coordinator.try_acquire() is False


def test_multiple_active_slots_must_all_be_released() -> None:
    coordinator = ShutdownCoordinator()

    assert coordinator.try_acquire()
    assert coordinator.try_acquire()
    assert coordinator.try_acquire()

    coordinator.request_shutdown()

    coordinator.release()
    assert coordinator.wait_for_active(0) is False

    coordinator.release()
    assert coordinator.wait_for_active(0) is False

    coordinator.release()
    assert coordinator.wait_for_active(0) is True


def test_zero_grace_does_not_require_a_clock_read_when_idle() -> None:
    def forbidden_clock() -> float:
        raise AssertionError("clock must not be read when no work is active")

    coordinator = ShutdownCoordinator(monotonic=forbidden_clock)
    coordinator.request_shutdown()

    assert coordinator.wait_for_active(0) is True