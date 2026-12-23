"""Application-wide logging configuration and structured JSON formatting."""

from __future__ import annotations

import json
import logging
import math
import re
import sys
from collections.abc import Mapping
from datetime import UTC, datetime

# Aligned with the secret-shape patterns enforced by ``app.worker.errors`` so
# structured records cannot carry credential-shaped strings even when the
# formatter is reused outside the worker package.
_SECRET_VALUE_PATTERNS = (
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bbearer\s+[A-Za-z0-9._~+/-]+=*", re.IGNORECASE),
    re.compile(r"\bbearer[_:-][A-Za-z0-9._~+/-]{20,}=*", re.IGNORECASE),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"\b[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@", re.IGNORECASE),
)
_FORBIDDEN_DATA_KEYS = frozenset(
    {
        "lease_token",
        "token",
        "secret",
        "password",
        "passwd",
        "credential",
        "authorization",
        "private_key",
        "api_key",
        "apikey",
        "payload",
        "source_code",
        "diff",
    }
)
_EVENT_NAME_PATTERN = re.compile(r"\A[a-z][a-z0-9_.-]{0,63}\Z")
_MAX_JSON_DEPTH = 8
_FALLBACK_TIMESTAMP = "1970-01-01T00:00:00.000Z"
_FALLBACK_EVENT = "log_serialization_failed"


def configure_logging(debug: bool = False) -> None:
    """Configure application-wide logging with a consistent format."""
    log_level = logging.DEBUG if debug else logging.INFO

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)

    root_logger = logging.getLogger()
    root_logger.setLevel(log_level)
    root_logger.handlers.clear()
    root_logger.addHandler(handler)

    # Reduce noise from third-party libraries unless debugging.
    logging.getLogger("uvicorn.access").setLevel(logging.INFO)
    logging.getLogger("sqlalchemy.engine").setLevel(
        logging.INFO if debug else logging.WARNING
    )


def get_logger(name: str) -> logging.Logger:
    """Return a module-scoped logger."""
    return logging.getLogger(name)


def _format_utc_timestamp(epoch: object) -> str:
    """Render a ``LogRecord`` creation timestamp as an ISO-8601 UTC string."""
    if type(epoch) not in (int, float):
        raise ValueError("invalid timestamp")
    seconds = float(epoch)
    if not math.isfinite(seconds):
        raise ValueError("invalid timestamp")
    return (
        datetime.fromtimestamp(seconds, tz=UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _contains_secret_shape(text: str) -> bool:
    return any(pattern.search(text) for pattern in _SECRET_VALUE_PATTERNS)


def _normalize_json_value(value: object, *, depth: int = 0) -> object:
    """Return a JSON-native value from an explicit type allowlist.

    Unknown objects are rejected instead of stringified so secrets or arbitrary
    ``__repr__`` output can never reach a log stream.
    """
    if depth > _MAX_JSON_DEPTH:
        raise ValueError("structured data exceeds maximum depth")

    if value is None or type(value) in (bool, int):
        return value
    if type(value) is str:
        if _contains_secret_shape(value):
            raise ValueError("structured value contains unsafe content")
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise ValueError("structured value must be finite")
        return value
    if isinstance(value, Mapping):
        normalized: dict[str, object] = {}
        for key, item in value.items():
            if type(key) is not str:
                raise TypeError("structured keys must be strings")
            lowered = key.lower()
            if key in _FORBIDDEN_DATA_KEYS or any(
                marker in lowered for marker in ("token", "secret", "password", "key")
            ):
                raise ValueError("structured key is not allowed")
            if _contains_secret_shape(key):
                raise ValueError("structured key contains unsafe content")
            normalized[key] = _normalize_json_value(item, depth=depth + 1)
        return normalized
    if isinstance(value, (list, tuple)):
        return [_normalize_json_value(item, depth=depth + 1) for item in value]
    raise TypeError("unsupported structured value")


def _fallback_json(*, timestamp: str, level: str, logger_name: str) -> str:
    """Return a fixed safe JSON payload without echoing record data or errors."""
    return json.dumps(
        {
            "timestamp": timestamp,
            "level": level,
            "logger": logger_name,
            "event": _FALLBACK_EVENT,
            "data": {},
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )


class JsonLogFormatter(logging.Formatter):
    """Format structured records as deterministic JSON from an allowlist.

    Only ``event`` and ``event_data`` are read from the record; arbitrary
    ``LogRecord`` attributes and the formatted message are never serialized.
    Any invalid or non-serializable content produces a fixed safe fallback
    event that contains no exception text or record values.
    """

    def format(self, record: logging.LogRecord) -> str:
        level = (
            record.levelname
            if type(record.levelname) is str
            and not _contains_secret_shape(record.levelname)
            else "UNKNOWN"
        )
        logger_name = (
            record.name
            if type(record.name) is str and not _contains_secret_shape(record.name)
            else "unknown"
        )
        try:
            timestamp = _format_utc_timestamp(record.created)
        except (TypeError, ValueError, OverflowError, OSError):
            timestamp = _FALLBACK_TIMESTAMP

        try:
            event = getattr(record, "event", None)
            if (
                type(event) is not str
                or not _EVENT_NAME_PATTERN.fullmatch(event)
                or _contains_secret_shape(event)
            ):
                raise ValueError("invalid event name")
            raw_data = getattr(record, "event_data", None)
            data = {} if raw_data is None else _normalize_json_value(raw_data)
            payload = {
                "timestamp": timestamp,
                "level": level,
                "logger": logger_name,
                "event": event,
                "data": data,
            }
            return json.dumps(
                payload,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
                allow_nan=False,
            )
        except Exception:  # noqa: BLE001 - formatting must never crash or echo hostile objects
            return _fallback_json(
                timestamp=timestamp,
                level=level,
                logger_name=logger_name,
            )


__all__ = ["JsonLogFormatter", "configure_logging", "get_logger"]
