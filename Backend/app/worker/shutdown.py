
"""Thread-safe coordination for graceful worker shutdown.

This module is database-free. It controls admission and tracks active worker
operations; it does not cancel handlers, modify job state, or manage leases.

A worker must acquire a slot before beginning discovery/claiming and release
it after the admitted operation has finished, including terminal persistence.
"""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable


def _validate_grace_seconds(value: object) -> float:
    """Validate a finite, non-negative shutdown grace period."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError("grace_seconds must be a finite non-negative number")

    try:
        seconds = float(value)
    except (OverflowError, TypeError, ValueError):
        raise ValueError(
            "grace_seconds must be a finite non-negative number"
        ) from None

    if not math.isfinite(seconds) or seconds < 0:
        raise ValueError("grace_seconds must be a finite non-negative number")

    return seconds


def _validate_monotonic_reading(value: object) -> float:
    """Validate and normalize one monotonic clock reading."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError("monotonic clock reading must be a finite number")

    try:
        reading = float(value)
    except (OverflowError, TypeError, ValueError):
        raise ValueError("monotonic clock reading must be a finite number") from None

    if not math.isfinite(reading):
        raise ValueError("monotonic clock reading must be a finite number")

    return reading


class ShutdownCoordinator:
    """Coordinate shutdown admission and bounded draining of active work."""

    def __init__(
        self,
        *,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if not callable(monotonic):
            raise TypeError("monotonic must be callable")

        self._monotonic = monotonic
        self._condition = threading.Condition()
        self._shutdown_requested = False
        self._active_count = 0

    def request_shutdown(self) -> bool:
        """Close admission; return True only for the first request."""
        with self._condition:
            if self._shutdown_requested:
                return False

            self._shutdown_requested = True
            self._condition.notify_all()
            return True

    def try_acquire(self) -> bool:
        """Atomically admit one operation unless shutdown has begun."""
        with self._condition:
            if self._shutdown_requested:
                return False

            self._active_count += 1
            return True

    def release(self) -> None:
        """Release one admitted operation and notify shutdown waiters."""
        with self._condition:
            if self._active_count == 0:
                raise RuntimeError("no active work slot to release")

            self._active_count -= 1
            if self._active_count == 0:
                self._condition.notify_all()

    def wait_for_active(self, grace_seconds: object) -> bool:
        """Wait for admitted operations to drain within the grace period.

        Shutdown must already have been requested. Returns True when all
        admitted operations have released their slots, otherwise False when
        the monotonic deadline expires.
        """
        grace = _validate_grace_seconds(grace_seconds)

        with self._condition:
            if not self._shutdown_requested:
                raise RuntimeError(
                    "shutdown must be requested before waiting for active work"
                )

            if self._active_count == 0:
                return True

            deadline = _validate_monotonic_reading(self._monotonic()) + grace

            while self._active_count:
                remaining = deadline - _validate_monotonic_reading(self._monotonic())

                if remaining <= 0:
                    return False

                self._condition.wait(timeout=remaining)

            return True


__all__ = ["ShutdownCoordinator"]