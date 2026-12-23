"""Isolated structured JSON event logging for the Codevanta worker.

This module is deliberately database-free and execution-free. It provides one
small, reusable event-logging interface for a future worker runtime, backed by
the standard-library :class:`app.core.logging.JsonLogFormatter`.

Every emitted event contains only an explicit allowlist of scalar fields.
``WorkerJsonFormatter`` re-validates every record at the handler boundary, so
direct standard-logger calls cannot bypass ``log_worker_event()`` validation.
Unknown fields (including lease tokens, payloads, credentials, and source code)
and secret-shaped values are rejected before anything is written to a stream.
"""

from __future__ import annotations

import logging
import math
import re
import sys
import threading
from typing import NoReturn, TextIO
from uuid import UUID

from app.core.job_lifecycle import EXECUTABLE_JOB_TYPES
from app.core.logging import JsonLogFormatter
from app.worker.errors import validate_error_code, validate_safe_error_text

WORKER_LOGGER_NAME = "app.worker.events"
WORKER_HANDLER_NAME = "codevanta-worker-json"

ALLOWED_EVENT_FIELDS: frozenset[str] = frozenset(
    {
        "event",
        "worker_id",
        "job_id",
        "job_type",
        "correlation_id",
        "outcome",
        "error_code",
        "duration_ms",
    }
)
FORBIDDEN_EVENT_FIELDS: frozenset[str] = frozenset(
    {
        "lease_token",
        "payload",
        "token",
        "access_token",
        "github_token",
        "installation_token",
        "password",
        "private_key",
        "api_key",
        "authorization",
        "source_code",
        "diff",
    }
)
VALID_OUTCOMES: frozenset[str] = frozenset(
    {
        "started",
        "succeeded",
        "failed",
        "timed_out",
        "exhausted",
        "lease_lost",
        "shutdown",
    }
)
_VALID_LEVELS: frozenset[int] = frozenset(
    {
        logging.DEBUG,
        logging.INFO,
        logging.WARNING,
        logging.ERROR,
        logging.CRITICAL,
    }
)
_STANDARD_LEVEL_NAMES: frozenset[str] = frozenset(
    {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
)
_DEFAULT_LEVEL_NAME = "UNKNOWN"
_DEFAULT_LOGGER_NAME = "unknown"
_DEFAULT_CREATED = 0.0
_EVENT_PATTERN = re.compile(r"\A[a-z][a-z0-9_.-]{0,63}\Z")
_LOGGER_NAME_PATTERN = re.compile(r"\A[A-Za-z0-9_.-]{1,128}\Z")
_ID_PATTERN = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_CANONICAL_UUID_PATTERN = re.compile(
    r"\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z"
)
_CONFIG_LOCK = threading.Lock()


def _reject_type(message: str) -> NoReturn:
    """Raise a fixed TypeError with suppressed implicit chaining."""
    raise TypeError(message) from None


def _reject_value(message: str) -> NoReturn:
    """Raise a fixed ValueError with suppressed implicit chaining."""
    raise ValueError(message) from None


def _validate_event(value: object) -> str:
    if type(value) is not str:
        _reject_type("event must be a string")
    if not _EVENT_PATTERN.fullmatch(value):
        _reject_value("event must be a safe lowercase event name")
    return validate_safe_error_text(value, field_name="event")


def _validate_worker_id(value: object) -> str:
    if type(value) is not str:
        _reject_type("worker_id must be a string")
    if not value or len(value) > 64 or not _ID_PATTERN.fullmatch(value):
        _reject_value("worker_id must be a safe identifier")
    return validate_safe_error_text(value, field_name="worker_id")


def _validate_job_id(value: object) -> str:
    if type(value) is not str:
        _reject_type("job_id must be a canonical UUID string")
    if not _CANONICAL_UUID_PATTERN.fullmatch(value):
        _reject_value("job_id must be a canonical UUID string")
    try:
        parsed = UUID(value)
    except (AttributeError, TypeError, ValueError):
        _reject_value("job_id must be a canonical UUID string")
    if str(parsed) != value:
        _reject_value("job_id must be a canonical UUID string")
    return value


def _validate_correlation_id(value: object) -> str:
    if type(value) is not str:
        _reject_type("correlation_id must be a string")
    if not value or len(value) > 128 or not _ID_PATTERN.fullmatch(value):
        _reject_value("correlation_id must be a safe identifier")
    return validate_safe_error_text(value, field_name="correlation_id")


def _validate_job_type(value: object) -> str:
    if type(value) is not str:
        _reject_type("job_type must be a string")
    if value not in EXECUTABLE_JOB_TYPES:
        _reject_value("job_type must be a registered executable job type")
    return value


def _validate_outcome(value: object) -> str:
    if type(value) is not str:
        _reject_type("outcome must be a string")
    if value not in VALID_OUTCOMES:
        _reject_value("outcome must be a recognized outcome")
    return value


def _validate_duration_ms(value: object) -> float:
    if type(value) not in (int, float):
        _reject_type("duration_ms must be a finite non-negative number")
    try:
        duration = float(value)
    except OverflowError:
        _reject_value("duration_ms must be a finite non-negative number")
    if not math.isfinite(duration) or duration < 0:
        _reject_value("duration_ms must be a finite non-negative number")
    return duration


def _validate_level(value: object) -> int:
    if type(value) is not int:
        _reject_type("level must be a standard logging level")
    if value not in _VALID_LEVELS:
        _reject_value("level must be a standard logging level")
    return value


_WORKER_DATA_FIELDS: frozenset[str] = ALLOWED_EVENT_FIELDS - {"event"}
_FIELD_VALIDATORS = {
    "job_id": _validate_job_id,
    "job_type": _validate_job_type,
    "correlation_id": _validate_correlation_id,
    "outcome": _validate_outcome,
    "error_code": validate_error_code,
    "duration_ms": _validate_duration_ms,
}
_CORE_JSON_FORMATTER = JsonLogFormatter()


def _validate_worker_record(record: logging.LogRecord) -> tuple[str, dict[str, object]]:
    """Re-validate a raw record at the worker logging boundary.

    Only ``event`` and ``event_data`` are read, and the resulting keys are
    checked against the exact ``ALLOWED_EVENT_FIELDS`` allowlist using the
    worker field validators. A missing or malformed record is rejected with a
    fixed message that never echoes the invalid input.
    """
    event = _validate_event(getattr(record, "event", None))
    raw_data = getattr(record, "event_data", None)
    if type(raw_data) is not dict:
        _reject_type("event_data must be a dictionary")

    keys = list(raw_data)
    if any(type(key) is not str for key in keys):
        _reject_type("event_data keys must be strings")
    if not set(keys) <= _WORKER_DATA_FIELDS:
        _reject_value("event contains unsupported fields")
    if "worker_id" not in raw_data:
        _reject_value("event requires worker_id")

    validated: dict[str, object] = {
        "worker_id": _validate_worker_id(raw_data["worker_id"])
    }
    for key in keys:
        if key == "worker_id":
            continue
        value = raw_data[key]
        if value is None:
            _reject_type("event field must not be None")
        validated[key] = _FIELD_VALIDATORS[key](value)
    return event, validated


def _safe_logger_name(value: object) -> str:
    if type(value) is str and _LOGGER_NAME_PATTERN.fullmatch(value):
        return value
    return _DEFAULT_LOGGER_NAME


def _safe_level_name(value: object) -> str:
    if type(value) is str and value in _STANDARD_LEVEL_NAMES:
        return value
    return _DEFAULT_LEVEL_NAME


def _safe_created(value: object) -> float:
    # Reject bool explicitly: bool is a subclass of int.
    if type(value) is bool or type(value) not in (int, float):
        return _DEFAULT_CREATED
    try:
        created = float(value)
    except (OverflowError, ValueError, TypeError):
        return _DEFAULT_CREATED
    if not math.isfinite(created):
        return _DEFAULT_CREATED
    return created


def _projected_record(
    record: logging.LogRecord,
    *,
    event: object,
    event_data: object,
) -> logging.LogRecord:
    """Build a minimal record containing only core fields and validated data."""
    projected = logging.LogRecord(
        name=_safe_logger_name(getattr(record, "name", None)),
        level=logging.INFO,
        pathname="",
        lineno=0,
        msg="",
        args=(),
        exc_info=None,
    )
    projected.levelname = _safe_level_name(getattr(record, "levelname", None))
    projected.created = _safe_created(getattr(record, "created", None))
    projected.event = event
    projected.event_data = event_data
    return projected


def _fallback_json(record: object) -> str:
    """Generate the fixed safe fallback for an invalid record.

    Only safe logger name, level name, and timestamp are preserved from the
    original record. The original message, args, exception information,
    arbitrary attributes, event data, and rejected values are never retained.
    """
    fallback = logging.LogRecord(
        name=_DEFAULT_LOGGER_NAME,
        level=logging.INFO,
        pathname="",
        lineno=0,
        msg="",
        args=(),
        exc_info=None,
    )
    fallback.levelname = _DEFAULT_LEVEL_NAME
    fallback.created = _DEFAULT_CREATED
    fallback.event = None
    fallback.event_data = None
    try:
        fallback.name = _safe_logger_name(getattr(record, "name", None))
        fallback.levelname = _safe_level_name(getattr(record, "levelname", None))
        fallback.created = _safe_created(getattr(record, "created", None))
    except Exception:  # noqa: BLE001 - metadata reads must never leak record contents
        fallback.name = _DEFAULT_LOGGER_NAME
        fallback.levelname = _DEFAULT_LEVEL_NAME
        fallback.created = _DEFAULT_CREATED

    try:
        return _CORE_JSON_FORMATTER.format(fallback)
    except Exception:  # noqa: BLE001 - fallback formatting must never raise
        return (
            '{"data":{},"event":"log_serialization_failed","level":"UNKNOWN",'
            '"logger":"unknown","timestamp":"1970-01-01T00:00:00.000Z"}'
        )


class WorkerJsonFormatter(JsonLogFormatter):
    """Worker-boundary JSON formatter enforcing ``ALLOWED_EVENT_FIELDS``.

    Direct standard-logger calls cannot bypass ``log_worker_event()``: every
    record is re-validated against the exact allowlist before serialization.
    Invalid records emit only the core formatter's fixed safe fallback event.
    The original message, arbitrary ``LogRecord`` attributes, rejected values,
    and exception details are never serialized.
    """

    def format(self, record: logging.LogRecord) -> str:
        try:
            event, data = _validate_worker_record(record)
            return _CORE_JSON_FORMATTER.format(
                _projected_record(record, event=event, event_data=data)
            )
        except Exception:  # noqa: BLE001 - fail closed without echoing record contents
            return _fallback_json(record)


def configure_worker_logging(*, stream: TextIO | None = None) -> logging.Logger:
    """Initialize the isolated worker event logger without duplicate handlers.

    The worker logger never propagates to the root logger, so it cannot produce
    mixed-format or duplicate output with :func:`app.core.logging.configure_logging`.
    Repeated calls reuse the existing named handler. If a named handler exists
    with an incorrect formatter, its formatter is corrected in place so the
    existing stream is preserved. Any other handlers attached to this logger are
    detached (but not closed) to prevent unsafe bypass logging.
    """
    logger = logging.getLogger(WORKER_LOGGER_NAME)
    with _CONFIG_LOCK:
        logger.setLevel(logging.DEBUG)
        logger.propagate = False
        named_handlers = [
            handler
            for handler in logger.handlers
            if handler.get_name() == WORKER_HANDLER_NAME
        ]
        if named_handlers:
            keeper = named_handlers[0]
        else:
            keeper = logging.StreamHandler(stream if stream is not None else sys.stdout)
            keeper.set_name(WORKER_HANDLER_NAME)

        if type(keeper.formatter) is not WorkerJsonFormatter:
            keeper.setFormatter(WorkerJsonFormatter())

        for handler in list(logger.handlers):
            if handler is not keeper:
                logger.removeHandler(handler)

        if keeper not in logger.handlers:
            logger.addHandler(keeper)
    return logger


def log_worker_event(
    *,
    event: object,
    worker_id: object,
    job_id: object = None,
    job_type: object = None,
    correlation_id: object = None,
    outcome: object = None,
    error_code: object = None,
    duration_ms: object = None,
    level: object = logging.INFO,
) -> None:
    """Emit one validated structured worker event.

    ``event`` and ``worker_id`` are required. Optional fields are omitted from
    the event when ``None``. Any invalid type, invalid identifier, unexpected
    field, or secret-shaped value is rejected without echoing the input.
    """
    safe_event = _validate_event(event)
    safe_worker_id = _validate_worker_id(worker_id)
    safe_level = _validate_level(level)

    data: dict[str, object] = {"worker_id": safe_worker_id}
    if job_id is not None:
        data["job_id"] = _validate_job_id(job_id)
    if job_type is not None:
        data["job_type"] = _validate_job_type(job_type)
    if correlation_id is not None:
        data["correlation_id"] = _validate_correlation_id(correlation_id)
    if outcome is not None:
        data["outcome"] = _validate_outcome(outcome)
    if error_code is not None:
        data["error_code"] = validate_error_code(error_code)
    if duration_ms is not None:
        data["duration_ms"] = _validate_duration_ms(duration_ms)

    if not (set(data) | {"event"}) <= ALLOWED_EVENT_FIELDS:
        _reject_value("event contains unsupported fields")

    logger = configure_worker_logging()
    logger.log(safe_level, "", extra={"event": safe_event, "event_data": data})


__all__ = [
    "ALLOWED_EVENT_FIELDS",
    "FORBIDDEN_EVENT_FIELDS",
    "VALID_OUTCOMES",
    "WORKER_HANDLER_NAME",
    "WORKER_LOGGER_NAME",
    "WorkerJsonFormatter",
    "configure_worker_logging",
    "log_worker_event",
]
