"""Immutable in-memory registry for executable job handlers.

This is an architecture component only. It maps each registered executable
job type to one structurally compatible ``JobHandler`` instance. It never
executes a handler, claims a job, touches a database, or performs external I/O.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import NoReturn

from app.worker.contracts import JobHandler, _validate_executable_job_type


class HandlerRegistryError(ValueError):
    """Safe, deterministic configuration error raised by this registry."""


def _invalid(message: str) -> NoReturn:
    """Raise a fixed configuration error with suppressed implicit chaining."""

    raise HandlerRegistryError(message) from None


_MISSING = object()


def _canonical_job_type(value: object) -> str:
    """Validate a job type once, converting failures to registry errors.

    The shared validator checks the exact built-in string type before any
    marker/executable registry membership test, so a crafted ``str`` subclass
    can never run its own ``__hash__`` or ``__eq__`` here.
    """

    try:
        return _validate_executable_job_type(value)
    except ValueError:
        _invalid("job_type must be a registered executable job type")


def _validate_handler(handler: object) -> str:
    """Validate one injected handler and return its canonical job type."""

    if isinstance(handler, type):
        _invalid("handler must be an instance, not a class")

    job_type = getattr(handler, "job_type", _MISSING)
    if job_type is _MISSING:
        _invalid("handler must expose a job_type")

    # Exact-type validation happens before any dictionary operation below.
    validated = _canonical_job_type(job_type)

    run = getattr(handler, "run", _MISSING)
    if run is _MISSING or not callable(run):
        _invalid("handler must expose a callable run")

    return validated


@dataclass(frozen=True, slots=True, init=False)
class HandlerRegistry:
    """Frozen, instance-local mapping of executable job types to handlers."""

    _handlers: Mapping[str, JobHandler] = field(repr=False)

    def __init__(self, handlers: Iterable[JobHandler]) -> None:
        try:
            supplied = iter(handlers)
        except TypeError:
            _invalid("handlers must be an iterable")

        entries: dict[str, JobHandler] = {}
        seen_types: set[type] = set()

        for handler in supplied:
            job_type = _validate_handler(handler)
            handler_type = type(handler)
            if handler_type in seen_types:
                _invalid("duplicate handler type in registry configuration")
            if job_type in entries:
                _invalid("duplicate job type in registry configuration")
            seen_types.add(handler_type)
            entries[job_type] = handler

        if not entries:
            _invalid("registry requires at least one handler")

        object.__setattr__(self, "_handlers", MappingProxyType(entries))

    def get_handler(self, job_type: object) -> JobHandler:
        """Return the registered handler without invoking it.

        Only an exact built-in string that names a registered executable job
        type can reach the internal mapping lookup.
        """

        validated = _canonical_job_type(job_type)
        handler = self._handlers.get(validated)
        if handler is None:
            _invalid("no handler registered for job type")
        return handler


__all__ = ["HandlerRegistry", "HandlerRegistryError"]
