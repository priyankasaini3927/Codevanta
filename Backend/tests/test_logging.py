"""Tests for application logging compatibility and structured JSON formatting."""

from __future__ import annotations

import io
import json
import logging
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime

import pytest

from app.core.logging import (
    JsonLogFormatter,
    configure_logging,
    get_logger,
)


class _HostileMapping(Mapping[str, object]):
    """Mapping whose iteration raises an unexpected secret-bearing error."""

    def __getitem__(self, key: str) -> object:
        raise RuntimeError("hostile getitem " + "ghp_" + "A" * 32)

    def __iter__(self):
        raise RuntimeError("hostile iter " + "ghp_" + "A" * 32)

    def __len__(self) -> int:
        return 1


_MISSING = object()
_EPOCH = 1767259200.123
_EXPECTED_TIMESTAMP = "2026-01-01T09:20:00.123Z"
_SECRET_TOKEN = "ghp_" + "A" * 32
_SECRET_JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghij"
_PRIVATE_KEY = "-----BEGIN RSA PRIVATE KEY-----"


@contextmanager
def _restore_root_logging() -> Iterator[None]:
    root = logging.getLogger()
    handlers = list(root.handlers)
    level = root.level
    third_party = {
        name: logging.getLogger(name).level
        for name in ("uvicorn.access", "sqlalchemy.engine")
    }
    try:
        yield
    finally:
        root.handlers[:] = handlers
        root.setLevel(level)
        for name, previous in third_party.items():
            logging.getLogger(name).setLevel(previous)


@pytest.fixture
def root_stream() -> Iterator[io.StringIO]:
    with _restore_root_logging():
        root = logging.getLogger()
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(logging.Formatter("%(message)s"))
        root.handlers[:] = [handler]
        root.setLevel(logging.DEBUG)
        yield stream
        handler.close()


def _record(
    *,
    name: str = "app.test",
    level: int = logging.INFO,
    event: object = _MISSING,
    event_data: object = _MISSING,
    created: object = _EPOCH,
    message: str = "ordinary message",
    extra: dict[str, object] | None = None,
) -> logging.LogRecord:
    record = logging.LogRecord(name, level, __file__, 1, message, (), None)
    record.created = created  # type: ignore[assignment]
    if event is not _MISSING:
        record.event = event  # type: ignore[attr-defined]
    if event_data is not _MISSING:
        record.event_data = event_data  # type: ignore[attr-defined]
    for key, value in (extra or {}).items():
        setattr(record, key, value)
    return record


def test_configure_logging_preserves_human_readable_text_format(capsys) -> None:
    with _restore_root_logging():
        configure_logging(debug=False)
        root = logging.getLogger()
        assert root.level == logging.INFO
        assert len(root.handlers) == 1
        assert type(root.handlers[0].formatter) is logging.Formatter

        get_logger("app.text_check").info("hello world")

    out = capsys.readouterr().out.strip()
    assert re.fullmatch(
        r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} \| INFO     \| app.text_check \| hello world",
        out,
    )
    assert '"timestamp"' not in out


def test_configure_logging_debug_mode_preserves_levels() -> None:
    with _restore_root_logging():
        configure_logging(debug=True)
        assert logging.getLogger().level == logging.DEBUG
        assert logging.getLogger("sqlalchemy.engine").level == logging.INFO
        assert logging.getLogger("uvicorn.access").level == logging.INFO


def test_get_logger_returns_module_scoped_logger() -> None:
    assert get_logger("app.example") is logging.getLogger("app.example")


def test_json_formatter_emits_valid_json_with_utc_timestamp() -> None:
    formatted = JsonLogFormatter().format(
        _record(event="worker.job.started", event_data={"job_id": "job-1"})
    )
    payload = json.loads(formatted)

    assert payload == {
        "timestamp": _EXPECTED_TIMESTAMP,
        "level": "INFO",
        "logger": "app.test",
        "event": "worker.job.started",
        "data": {"job_id": "job-1"},
    }


def test_json_formatter_handles_level_and_logger_name() -> None:
    payload = json.loads(
        JsonLogFormatter().format(
            _record(
                name="app.worker.custom",
                level=logging.ERROR,
                event="worker.job.failed",
            )
        )
    )

    assert payload["level"] == "ERROR"
    assert payload["logger"] == "app.worker.custom"
    assert payload["data"] == {}


def test_json_formatter_handles_structured_event_data() -> None:
    event_data = {
        "worker_id": "worker-1",
        "outcome": "failed",
        "duration_ms": 12.5,
        "attempts": [1, 2],
        "nested": {
            "error_code": "execution_timeout",
            "retryable": True,
            "detail": None,
        },
    }
    payload = json.loads(
        JsonLogFormatter().format(
            _record(event="worker.job.failed", event_data=event_data)
        )
    )

    assert payload["data"] == event_data


def test_json_formatter_serializes_deterministically() -> None:
    formatter = JsonLogFormatter()
    first = formatter.format(
        _record(
            event="worker.job.started",
            event_data={"b": 2, "a": {"y": 1, "x": 0}},
        )
    )
    second = formatter.format(
        _record(
            event="worker.job.started",
            event_data={"a": {"x": 0, "y": 1}, "b": 2},
        )
    )

    assert first == second
    assert first == (
        '{"data":{"a":{"x":0,"y":1},"b":2},"event":"worker.job.started",'
        '"level":"INFO","logger":"app.test","timestamp":"2026-01-01T09:20:00.123Z"}'
    )


@pytest.mark.parametrize(
    "unsupported",
    [
        object(),
        b"raw-bytes",
        datetime(2026, 1, 1),
        {1, 2},
        {"bad-key": object()},
        {1: "non-string-key"},
        float("nan"),
        float("inf"),
        float("-inf"),
        {"nested": [1, {"value": object()}]},
        _HostileMapping(),
    ],
)
def test_json_formatter_falls_back_safely_on_unsupported_values(
    unsupported: object,
) -> None:
    formatted = JsonLogFormatter().format(
        _record(event="worker.job.started", event_data={"detail": unsupported})
    )
    payload = json.loads(formatted)

    assert payload["event"] == "log_serialization_failed"
    assert payload["data"] == {}
    assert payload["timestamp"] == _EXPECTED_TIMESTAMP
    assert "object at" not in formatted
    assert "unsupported" not in formatted.lower()
    assert "hostile" not in formatted.lower()
    assert _SECRET_TOKEN not in formatted


@pytest.mark.parametrize(
    "event",
    [
        None,
        123,
        True,
        "",
        "UPPER",
        "invalid event",
        "x" * 65,
        _SECRET_TOKEN,
        "worker." + _SECRET_TOKEN,
    ],
)
def test_json_formatter_rejects_invalid_event_names_without_echoing(
    event: object,
) -> None:
    formatted = JsonLogFormatter().format(_record(event=event))
    payload = json.loads(formatted)

    assert payload["event"] == "log_serialization_failed"
    assert _SECRET_TOKEN not in formatted


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("worker_id", _SECRET_TOKEN),
        ("jwt", _SECRET_JWT),
        ("note", _PRIVATE_KEY),
        ("lease_token", "11111111-1111-4111-8111-111111111111"),
        ("payload", '{"repository": "secret"}'),
        ("authorization", "Bearer " + _SECRET_TOKEN),
        ("dsn", "mysql+pymysql://user:supersecret@db.internal:3306/codevanta_db"),
    ],
)
def test_json_formatter_omits_secret_shaped_values_and_forbidden_keys(
    key: str,
    value: str,
) -> None:
    formatted = JsonLogFormatter().format(
        _record(event="worker.job.started", event_data={key: value})
    )
    payload = json.loads(formatted)

    assert payload["event"] == "log_serialization_failed"
    assert payload["data"] == {}
    for secret in (_SECRET_TOKEN, _SECRET_JWT, _PRIVATE_KEY, "Bearer", "supersecret"):
        assert secret not in formatted


def test_json_formatter_does_not_serialize_arbitrary_record_attributes() -> None:
    record = _record(
        event="worker.job.started",
        event_data={"worker_id": "worker-1"},
        message="ordinary message with " + _SECRET_TOKEN,
        extra={
            "lease_token": "22222222-2222-4222-8222-222222222222",
            "password": _PRIVATE_KEY,
            "secret_marker": _SECRET_TOKEN,
            "request": object(),
            "args": (_SECRET_JWT,),
        },
    )
    formatted = JsonLogFormatter().format(record)
    payload = json.loads(formatted)

    assert set(payload) == {"timestamp", "level", "logger", "event", "data"}
    assert payload["data"] == {"worker_id": "worker-1"}
    for secret in (
        _SECRET_TOKEN,
        _SECRET_JWT,
        _PRIVATE_KEY,
        "secret_marker",
        "request",
    ):
        assert secret not in formatted


def test_json_formatter_handles_invalid_timestamp_without_crashing() -> None:
    payload = json.loads(JsonLogFormatter().format(_record(created=float("nan"))))

    assert payload["timestamp"] == "1970-01-01T00:00:00.000Z"
    assert payload["event"] == "log_serialization_failed"


def test_json_formatter_can_be_attached_to_an_isolated_handler(
    root_stream: io.StringIO,
) -> None:
    logger = get_logger("app.isolated.json")
    handler = logging.StreamHandler(root_stream)
    handler.setFormatter(JsonLogFormatter())
    logger.addHandler(handler)
    logger.propagate = False
    try:
        logger.info(
            "ignored message",
            extra={"event": "worker.job.started", "event_data": {"worker_id": "w1"}},
        )
    finally:
        logger.removeHandler(handler)
        handler.close()

    payload = json.loads(root_stream.getvalue().strip())
    assert payload["event"] == "worker.job.started"
    assert payload["data"] == {"worker_id": "w1"}
    assert "ignored message" not in root_stream.getvalue()
