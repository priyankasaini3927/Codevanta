"""Deterministic tests for isolated structured worker event logging."""

from __future__ import annotations

import io
import json
import logging
import re
import sys
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime

import pytest

from app.core.logging import configure_logging
from app.worker.logging import (
    ALLOWED_EVENT_FIELDS,
    FORBIDDEN_EVENT_FIELDS,
    WORKER_HANDLER_NAME,
    WORKER_LOGGER_NAME,
    WorkerJsonFormatter,
    configure_worker_logging,
    log_worker_event,
)

JOB_ID = "11111111-1111-4111-8111-111111111111"
LEASE_TOKEN = "22222222-2222-4222-8222-222222222222"
SECRETS = (
    "ghp_abcdefghijklmnopqrstuvwxyz012345",
    "github_pat_11ABCDEFGHIJKLMNOPQRSTUVWXYZ_abcdefghijklmnopqrstuvwxyz",
    "-----BEGIN RSA PRIVATE KEY-----",
    "Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghij",
    "AKIAIOSFODNN7EXAMPLE",
    "sk-proj-abcdefghijklmnopqrstuvwxyz",
    "mysql+pymysql://user:supersecret@db.internal:3306/codevanta_db",
)
_UTC_TIMESTAMP_PATTERN = re.compile(r"\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z\Z")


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
def worker_logging() -> Iterator[tuple[logging.Logger, io.StringIO]]:
    logger = logging.getLogger(WORKER_LOGGER_NAME)
    saved_handlers = list(logger.handlers)
    saved_level = logger.level
    saved_propagate = logger.propagate
    logger.handlers[:] = []
    stream = io.StringIO()
    try:
        configured = configure_worker_logging(stream=stream)
        yield configured, stream
    finally:
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()
        logger.handlers[:] = saved_handlers
        logger.setLevel(saved_level)
        logger.propagate = saved_propagate


class _HostileMapping(Mapping[str, object]):
    def __init__(self) -> None:
        self.keys_called = 0
        self.getitem_called = 0
        self.iter_called = 0
        self.len_called = 0

    def __getitem__(self, key: str) -> object:
        self.getitem_called += 1
        raise AssertionError("hostile __getitem__ called")

    def __iter__(self):
        self.iter_called += 1
        raise AssertionError("hostile __iter__ called")

    def __len__(self) -> int:
        self.len_called += 1
        raise AssertionError("hostile __len__ called")

    def keys(self):  # type: ignore[override]
        self.keys_called += 1
        raise AssertionError("hostile keys called")


def _events(stream: io.StringIO) -> list[dict[str, object]]:
    return [json.loads(line) for line in stream.getvalue().splitlines()]


def _assert_no_secrets(output: str) -> None:
    for secret in SECRETS:
        assert secret not in output


def test_valid_worker_event_emits_structured_json(worker_logging) -> None:
    _, stream = worker_logging

    log_worker_event(
        event="worker.job.completed",
        worker_id="worker-1",
        job_id=JOB_ID,
        job_type="analysis_run",
        correlation_id="corr-1",
        outcome="succeeded",
        duration_ms=12.5,
    )

    events = _events(stream)
    assert len(events) == 1
    event = events[0]
    assert set(event) == {"timestamp", "level", "logger", "event", "data"}
    assert isinstance(event["timestamp"], str)
    assert _UTC_TIMESTAMP_PATTERN.fullmatch(event["timestamp"])
    parsed = datetime.fromisoformat(event["timestamp"])
    assert parsed.tzinfo == UTC
    assert abs(parsed - datetime.now(UTC)).total_seconds() < 5
    assert event["level"] == "INFO"
    assert event["logger"] == WORKER_LOGGER_NAME
    assert event["event"] == "worker.job.completed"
    assert event["data"] == {
        "worker_id": "worker-1",
        "job_id": JOB_ID,
        "job_type": "analysis_run",
        "correlation_id": "corr-1",
        "outcome": "succeeded",
        "duration_ms": 12.5,
    }
    assert set(event["data"]) | {"event"} <= ALLOWED_EVENT_FIELDS
    _assert_no_secrets(stream.getvalue())


def test_required_fields_and_optional_field_omission(worker_logging) -> None:
    _, stream = worker_logging

    log_worker_event(event="worker.job.started", worker_id="worker-1")
    log_worker_event(
        event="worker.job.failed",
        worker_id="worker-1",
        job_id=JOB_ID,
        error_code="execution_timeout",
        duration_ms=0,
        level=logging.ERROR,
    )

    first, second = _events(stream)
    assert first["event"] == "worker.job.started"
    assert first["data"] == {"worker_id": "worker-1"}
    assert first["level"] == "INFO"
    assert second["event"] == "worker.job.failed"
    assert second["level"] == "ERROR"
    assert second["data"] == {
        "worker_id": "worker-1",
        "job_id": JOB_ID,
        "error_code": "execution_timeout",
        "duration_ms": 0.0,
    }
    _assert_no_secrets(stream.getvalue())


@pytest.mark.parametrize(
    "kwargs",
    [
        {"worker_id": "worker-1"},
        {"event": "worker.job.started"},
        {"event": None, "worker_id": "worker-1"},
        {"event": "worker.job.started", "worker_id": None},
        {"event": 123, "worker_id": "worker-1"},
        {"event": "worker.job.started", "worker_id": 123},
        {"event": "worker.job.started", "worker_id": True},
    ],
)
def test_missing_or_malformed_required_fields_are_rejected(
    worker_logging,
    kwargs: dict[str, object],
) -> None:
    _, stream = worker_logging

    with pytest.raises((TypeError, ValueError)):
        log_worker_event(**kwargs)  # type: ignore[arg-type]

    assert stream.getvalue() == ""


@pytest.mark.parametrize(
    "worker_id",
    [
        "",
        "   ",
        "bad/id",
        "has space",
        "x" * 65,
        SECRETS[0],
        True,
        None,
    ],
)
def test_invalid_worker_ids_are_rejected(worker_logging, worker_id: object) -> None:
    _, stream = worker_logging

    with pytest.raises((TypeError, ValueError)):
        log_worker_event(event="worker.job.started", worker_id=worker_id)

    assert stream.getvalue() == ""
    _assert_no_secrets(stream.getvalue())


@pytest.mark.parametrize(
    "job_id",
    [
        "",
        "not-a-uuid",
        "11111111111141118111111111111111",
        "AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA",
        " " + JOB_ID,
        {"job_id": JOB_ID},
        True,
    ],
)
def test_invalid_job_ids_are_rejected(worker_logging, job_id: object) -> None:
    _, stream = worker_logging

    with pytest.raises((TypeError, ValueError)):
        log_worker_event(
            event="worker.job.started",
            worker_id="worker-1",
            job_id=job_id,
        )

    assert stream.getvalue() == ""
    _assert_no_secrets(stream.getvalue())


@pytest.mark.parametrize(
    "event",
    [
        "",
        "UPPER_CASE",
        "event with space",
        "x" * 65,
        "worker.job;drop",
        SECRETS[0],
        b"worker.job.started",
        None,
    ],
)
def test_invalid_event_names_are_rejected(worker_logging, event: object) -> None:
    _, stream = worker_logging

    with pytest.raises((TypeError, ValueError)):
        log_worker_event(event=event, worker_id="worker-1")

    assert stream.getvalue() == ""
    _assert_no_secrets(stream.getvalue())


@pytest.mark.parametrize(
    "outcome",
    ["", "SUCCEEDED", "unknown", "ghp_" + "A" * 32, 1, True],
)
def test_invalid_outcomes_are_rejected(worker_logging, outcome: object) -> None:
    _, stream = worker_logging

    with pytest.raises((TypeError, ValueError)):
        log_worker_event(
            event="worker.job.completed",
            worker_id="worker-1",
            outcome=outcome,
        )

    assert stream.getvalue() == ""
    _assert_no_secrets(stream.getvalue())


@pytest.mark.parametrize(
    "duration_ms",
    [-1, -0.5, float("nan"), float("inf"), float("-inf"), True, "12", 10**400],
)
def test_invalid_durations_are_rejected(worker_logging, duration_ms: object) -> None:
    _, stream = worker_logging

    with pytest.raises((TypeError, ValueError)):
        log_worker_event(
            event="worker.job.completed",
            worker_id="worker-1",
            duration_ms=duration_ms,
        )

    assert stream.getvalue() == ""
    _assert_no_secrets(stream.getvalue())


@pytest.mark.parametrize("level", ["INFO", 99, True, None])
def test_invalid_log_levels_are_rejected(worker_logging, level: object) -> None:
    _, stream = worker_logging

    with pytest.raises((TypeError, ValueError)):
        log_worker_event(
            event="worker.job.started",
            worker_id="worker-1",
            level=level,
        )

    assert stream.getvalue() == ""


@pytest.mark.parametrize("secret", SECRETS)
@pytest.mark.parametrize(
    "field",
    ["event", "worker_id", "correlation_id", "error_code", "outcome", "job_type"],
)
def test_secret_shaped_values_are_rejected_without_echo(
    worker_logging,
    secret: str,
    field: str,
) -> None:
    _, stream = worker_logging
    kwargs: dict[str, object] = {"event": "worker.job.started", "worker_id": "worker-1"}
    kwargs[field] = secret

    with pytest.raises((TypeError, ValueError)) as caught:
        log_worker_event(**kwargs)

    assert stream.getvalue() == ""
    assert secret not in str(caught.value)
    _assert_no_secrets(str(caught.value))
    _assert_no_secrets(stream.getvalue())


@pytest.mark.parametrize("field", sorted(FORBIDDEN_EVENT_FIELDS))
def test_forbidden_field_names_are_rejected(worker_logging, field: str) -> None:
    _, stream = worker_logging
    secret = SECRETS[0]

    with pytest.raises(TypeError) as caught:
        log_worker_event(
            event="worker.job.started",
            worker_id="worker-1",
            **{field: secret},
        )

    assert stream.getvalue() == ""
    assert secret not in str(caught.value)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("lease_token", LEASE_TOKEN),
        ("payload", '{"repository": "private", "token": "' + SECRETS[0] + '"}'),
        ("authorization", "Bearer " + SECRETS[0]),
        (
            "source_code",
            "const key = '" + SECRETS[0] + "';\n--- a/file.py\n+++ b/file.py",
        ),
    ],
)
def test_direct_logger_extra_cannot_leak_sensitive_data(
    worker_logging,
    field: str,
    value: str,
) -> None:
    logger, stream = worker_logging

    logger.info(
        "message with " + SECRETS[0],
        extra={
            "event": "worker.job.started",
            "event_data": {"worker_id": "worker-1", field: value},
        },
    )

    events = _events(stream)
    assert len(events) == 1
    assert events[0]["event"] == "log_serialization_failed"
    assert events[0]["data"] == {}
    output = stream.getvalue()
    assert LEASE_TOKEN not in output
    assert SECRETS[0] not in output
    assert "--- a/file.py" not in output
    _assert_no_secrets(output)


def test_repeated_initialization_does_not_create_duplicate_handlers_or_output(
    worker_logging,
) -> None:
    logger, stream = worker_logging

    first = configure_worker_logging(stream=stream)
    second = configure_worker_logging(stream=stream)
    third = configure_worker_logging()

    assert first is second is third is logger
    worker_handlers = [
        handler
        for handler in logger.handlers
        if handler.get_name() == WORKER_HANDLER_NAME
    ]
    assert len(worker_handlers) == 1
    assert logger.propagate is False

    log_worker_event(event="worker.job.started", worker_id="worker-1")
    log_worker_event(event="worker.job.completed", worker_id="worker-1")

    assert len(_events(stream)) == 2
    _assert_no_secrets(stream.getvalue())


def test_worker_logger_does_not_propagate_to_root_handlers(worker_logging) -> None:
    logger, stream = worker_logging
    assert logger.propagate is False

    with _restore_root_logging():
        root = logging.getLogger()
        root_stream = io.StringIO()
        handler = logging.StreamHandler(root_stream)
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)

        log_worker_event(event="worker.job.started", worker_id="worker-1")

        assert root_stream.getvalue() == ""
        assert len(_events(stream)) == 1


def test_worker_logging_is_compatible_with_application_configuration(
    worker_logging,
) -> None:
    _, stream = worker_logging

    with _restore_root_logging():
        configure_logging(debug=False)
        logging.getLogger("app.text_check").info("application text line")
        log_worker_event(event="worker.job.started", worker_id="worker-1")

    events = _events(stream)
    assert len(events) == 1
    assert events[0]["event"] == "worker.job.started"
    assert events[0]["data"] == {"worker_id": "worker-1"}
    assert "application text line" not in stream.getvalue()
    _assert_no_secrets(stream.getvalue())


def _assert_only_safe_fallback(
    stream: io.StringIO,
    *,
    logger_name: str = WORKER_LOGGER_NAME,
    level: str = "INFO",
    timestamp: str | None = None,
    rejected: tuple[object, ...] = (),
) -> dict[str, object]:
    output = stream.getvalue()
    lines = output.splitlines()
    assert len(lines) == 1
    event = json.loads(lines[0])
    expected_timestamp = timestamp or event["timestamp"]
    expected = {
        "timestamp": expected_timestamp,
        "level": level,
        "logger": logger_name,
        "event": "log_serialization_failed",
        "data": {},
    }
    expected_line = json.dumps(
        expected,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    assert output == expected_line + "\n"
    assert event == expected
    assert isinstance(event["timestamp"], str)
    assert _UTC_TIMESTAMP_PATTERN.fullmatch(event["timestamp"])
    for value in rejected:
        marker = str(value)
        if not marker or marker in expected_line:
            continue
        assert marker not in output
    _assert_no_secrets(output)
    return event


def test_configure_worker_logging_attaches_worker_formatter(worker_logging) -> None:
    logger, _ = worker_logging
    worker_handlers = [
        handler
        for handler in logger.handlers
        if handler.get_name() == WORKER_HANDLER_NAME
    ]
    assert len(worker_handlers) == 1
    assert type(worker_handlers[0].formatter) is WorkerJsonFormatter


def test_configure_worker_logging_replaces_unsafe_named_handler_formatter() -> None:
    logger = logging.getLogger(WORKER_LOGGER_NAME)
    saved_handlers = list(logger.handlers)
    saved_level = logger.level
    saved_propagate = logger.propagate
    logger.handlers[:] = []
    stream = io.StringIO()
    unrelated_stream = io.StringIO()
    try:
        unrelated = logging.StreamHandler(unrelated_stream)
        unrelated.set_name("unrelated-handler")
        unrelated.setFormatter(logging.Formatter("UNRELATED:%(message)s"))

        unsafe = logging.StreamHandler(stream)
        unsafe.set_name(WORKER_HANDLER_NAME)
        unsafe.setFormatter(logging.Formatter("%(message)s %(event_data)s"))

        logger.addHandler(unrelated)
        logger.addHandler(unsafe)
        logger.propagate = True

        configured = configure_worker_logging()

        named = [h for h in logger.handlers if h.get_name() == WORKER_HANDLER_NAME]
        assert configured is logger
        assert len(named) == 1
        assert named[0] is unsafe
        assert type(named[0].formatter) is WorkerJsonFormatter
        assert named[0].stream is stream
        assert logger.propagate is False
        assert logger.handlers == [unsafe]
        # Unrelated handler is detached but must NOT be closed (caller-owned).
        assert unrelated not in logger.handlers
        assert unrelated.stream is unrelated_stream
        assert not unrelated_stream.closed
        assert unrelated.formatter._fmt == "UNRELATED:%(message)s"

        logger.error(
            "secret message " + SECRETS[0],
            extra={
                "event": "worker.job.started",
                "event_data": {"worker_id": "bad/id", "repository_source": SECRETS[1]},
            },
        )

        assert unrelated_stream.getvalue() == ""
        output = stream.getvalue()
        lines = output.splitlines()
        assert len(lines) == 1
        event = json.loads(lines[0])
        assert event["event"] == "log_serialization_failed"
        assert event["data"] == {}
        assert event["logger"] == WORKER_LOGGER_NAME
        assert event["level"] == "ERROR"
        assert SECRETS[0] not in output
        assert SECRETS[1] not in output
        assert "repository_source" not in output
        assert "secret message" not in output

        configure_worker_logging()
        configure_worker_logging()

        named_after = [
            h for h in logger.handlers if h.get_name() == WORKER_HANDLER_NAME
        ]
        assert len(named_after) == 1
        assert named_after[0] is unsafe
        assert type(named_after[0].formatter) is WorkerJsonFormatter
        assert logger.handlers == [unsafe]
        assert unrelated_stream.getvalue() == ""

        log_worker_event(event="worker.job.started", worker_id="worker-1")
        assert len(stream.getvalue().splitlines()) == 2
        assert unrelated_stream.getvalue() == ""
        assert not unrelated_stream.closed
    finally:
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()
        logger.handlers[:] = saved_handlers
        logger.setLevel(saved_level)
        logger.propagate = saved_propagate


def test_direct_logger_accepts_only_valid_allowlisted_fields(worker_logging) -> None:
    logger, stream = worker_logging

    logger.info(
        "message that must never be serialized",
        extra={
            "event": "worker.job.completed",
            "event_data": {
                "worker_id": "worker-1",
                "job_id": JOB_ID,
                "job_type": "analysis_run",
                "correlation_id": "corr-1",
                "outcome": "succeeded",
                "error_code": "execution_timeout",
                "duration_ms": 12.5,
            },
        },
    )

    events = _events(stream)
    assert len(events) == 1
    assert events[0]["event"] == "worker.job.completed"
    assert events[0]["data"] == {
        "worker_id": "worker-1",
        "job_id": JOB_ID,
        "job_type": "analysis_run",
        "correlation_id": "corr-1",
        "outcome": "succeeded",
        "error_code": "execution_timeout",
        "duration_ms": 12.5,
    }
    assert set(events[0]["data"]) | {"event"} == ALLOWED_EVENT_FIELDS
    assert "message that must never be serialized" not in stream.getvalue()


def test_log_worker_event_behavior_remains_unchanged(worker_logging) -> None:
    _, stream = worker_logging

    log_worker_event(
        event="worker.job.failed",
        worker_id="worker-1",
        job_id=JOB_ID,
        outcome="failed",
        error_code="execution_timeout",
        duration_ms=42,
        level=logging.ERROR,
    )

    events = _events(stream)
    assert len(events) == 1
    assert events[0]["event"] == "worker.job.failed"
    assert events[0]["level"] == "ERROR"
    assert events[0]["data"] == {
        "worker_id": "worker-1",
        "job_id": JOB_ID,
        "outcome": "failed",
        "error_code": "execution_timeout",
        "duration_ms": 42.0,
    }


def test_direct_logger_rejects_repository_source(worker_logging) -> None:
    logger, stream = worker_logging
    repository_source = "https://github.com/acme/private-repo/pull/7.diff"

    logger.info(
        "ordinary message",
        extra={
            "event": "worker.job.started",
            "event_data": {
                "worker_id": "worker-1",
                "repository_source": repository_source,
            },
        },
    )

    _assert_only_safe_fallback(
        stream, rejected=("repository_source", repository_source)
    )


@pytest.mark.parametrize(
    "unknown_fields",
    [
        {"extra_field": "benign"},
        {"env": "production", "region": "us-east-1"},
        {"repository_url": "https://github.com/acme/private"},
        {"event": "worker.job.started", "worker_id": "worker-1"},
        {"count": 3, "nested": {"safe": True}},
    ],
)
def test_direct_logger_rejects_arbitrary_unknown_fields(
    worker_logging,
    unknown_fields: dict[str, object],
) -> None:
    logger, stream = worker_logging

    logger.info(
        "ordinary message",
        extra={
            "event": "worker.job.started",
            "event_data": {"worker_id": "worker-1", **unknown_fields},
        },
    )

    _assert_only_safe_fallback(stream, rejected=tuple(unknown_fields))


@pytest.mark.parametrize(
    "event_data",
    [
        None,
        "worker-1",
        ["worker-1"],
        {"job_id": JOB_ID},
        {"worker_id": None},
        {"worker_id": "worker-1", "job_type": None},
        {"worker_id": "worker-1", "duration_ms": None},
        {1: "worker-1"},
        [],
    ],
)
def test_direct_logger_rejects_malformed_structured_records(
    worker_logging,
    event_data: object,
) -> None:
    logger, stream = worker_logging

    logger.info(
        "ordinary message",
        extra={"event": "worker.job.started", "event_data": event_data},
    )

    _assert_only_safe_fallback(
        stream,
        logger_name=WORKER_LOGGER_NAME,
        level="INFO",
        timestamp=json.loads(stream.getvalue())["timestamp"],
    )


def test_direct_logger_rejects_flat_extra_fields_without_event_data(
    worker_logging,
) -> None:
    logger, stream = worker_logging

    logger.info(
        "ordinary message",
        extra={
            "event": "worker.job.started",
            "worker_id": "worker-1",
            "repository_source": "https://github.com/acme/private",
        },
    )

    _assert_only_safe_fallback(
        stream,
        logger_name=WORKER_LOGGER_NAME,
        level="INFO",
        timestamp=json.loads(stream.getvalue())["timestamp"],
        rejected=("repository_source", "worker-1"),
    )


@pytest.mark.parametrize(
    "worker_id",
    ["", "bad/id", "has space", "x" * 65, SECRETS[0], None, 123, True],
)
def test_direct_logger_rejects_invalid_worker_id(
    worker_logging,
    worker_id: object,
) -> None:
    logger, stream = worker_logging

    logger.info(
        "ordinary message",
        extra={
            "event": "worker.job.started",
            "event_data": {"worker_id": worker_id},
        },
    )

    _assert_only_safe_fallback(stream, rejected=(worker_id,))


@pytest.mark.parametrize(
    "job_id",
    [
        "",
        "not-a-uuid",
        "AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA",
        " " + JOB_ID,
        {"job_id": JOB_ID},
        None,
        True,
    ],
)
def test_direct_logger_rejects_invalid_job_id(
    worker_logging,
    job_id: object,
) -> None:
    logger, stream = worker_logging

    logger.info(
        "ordinary message",
        extra={
            "event": "worker.job.completed",
            "event_data": {"worker_id": "worker-1", "job_id": job_id},
        },
    )

    _assert_only_safe_fallback(stream, rejected=(job_id,))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("job_type", "unknown_type"),
        ("job_type", "github_webhook_delivery"),
        ("job_type", SECRETS[0]),
        ("job_type", None),
        ("outcome", "unknown"),
        ("outcome", "SUCCEEDED"),
        ("outcome", SECRETS[0]),
        ("outcome", 1),
        ("correlation_id", "bad/correlation"),
        ("error_code", "INVALID CODE"),
        ("error_code", "token_leak"),
    ],
)
def test_direct_logger_rejects_invalid_job_type_outcome_and_related_fields(
    worker_logging,
    field: str,
    value: object,
) -> None:
    logger, stream = worker_logging

    logger.info(
        "ordinary message",
        extra={
            "event": "worker.job.completed",
            "event_data": {"worker_id": "worker-1", field: value},
        },
    )

    _assert_only_safe_fallback(stream, rejected=(field, value))


@pytest.mark.parametrize(
    "duration_ms",
    [-1, -0.5, float("nan"), float("inf"), float("-inf"), True, "12", None, 10**400],
)
def test_direct_logger_rejects_unsupported_duration(
    worker_logging,
    duration_ms: object,
) -> None:
    logger, stream = worker_logging

    logger.info(
        "ordinary message",
        extra={
            "event": "worker.job.completed",
            "event_data": {"worker_id": "worker-1", "duration_ms": duration_ms},
        },
    )

    _assert_only_safe_fallback(stream, rejected=(duration_ms,))


@pytest.mark.parametrize("field", sorted(FORBIDDEN_EVENT_FIELDS))
def test_direct_logger_rejects_forbidden_fields(
    worker_logging,
    field: str,
) -> None:
    logger, stream = worker_logging
    secret = SECRETS[0]

    logger.info(
        "ordinary message with " + secret,
        extra={
            "event": "worker.job.started",
            "event_data": {"worker_id": "worker-1", field: secret},
        },
    )

    _assert_only_safe_fallback(stream, rejected=(field, secret))


@pytest.mark.parametrize("secret", SECRETS)
@pytest.mark.parametrize(
    ("field", "base_data"),
    [
        ("event", {"worker_id": "worker-1"}),
        ("worker_id", {}),
        ("correlation_id", {"worker_id": "worker-1"}),
    ],
)
def test_direct_logger_rejects_secret_shaped_values(
    worker_logging,
    secret: str,
    field: str,
    base_data: dict[str, str],
) -> None:
    logger, stream = worker_logging
    extra_data = {**base_data, field: secret}
    extra: dict[str, object] = {"event_data": extra_data}
    if field != "event":
        extra["event"] = "worker.job.started"

    logger.info("ordinary message with " + secret, extra=extra)

    _assert_only_safe_fallback(stream, rejected=(secret,))


def test_direct_logger_rejects_invalid_event_name(worker_logging) -> None:
    logger, stream = worker_logging
    bad_event = "worker." + SECRETS[0]

    logger.info(
        "ordinary message",
        extra={"event": bad_event, "event_data": {"worker_id": "worker-1"}},
    )

    _assert_only_safe_fallback(stream, rejected=(bad_event,))


def test_direct_logger_does_not_serialize_exception_details(worker_logging) -> None:
    logger, stream = worker_logging
    secret = SECRETS[0]
    try:
        raise RuntimeError("failure with " + secret)
    except RuntimeError:
        logger.exception(
            "message with " + secret,
            extra={
                "event": "worker.job.started",
                "event_data": {"worker_id": "worker-1", "repository_source": "private"},
            },
        )

    _assert_only_safe_fallback(
        stream,
        level="ERROR",
        rejected=(secret, "RuntimeError", "repository_source", "Traceback"),
    )


def test_direct_logger_rejects_hostile_mapping_without_invoking_methods() -> None:
    formatter = WorkerJsonFormatter()
    hostile = _HostileMapping()
    record = logging.LogRecord(
        name=WORKER_LOGGER_NAME,
        level=logging.WARNING,
        pathname=__file__,
        lineno=1,
        msg="message with " + SECRETS[0],
        args=(),
        exc_info=None,
    )
    record.created = 123.456
    record.event = "worker.job.started"
    record.event_data = hostile

    output = formatter.format(record) + "\n"

    assert hostile.keys_called == 0
    assert hostile.getitem_called == 0
    assert hostile.iter_called == 0
    assert hostile.len_called == 0

    stream = io.StringIO(output)
    _assert_only_safe_fallback(
        stream,
        logger_name=WORKER_LOGGER_NAME,
        level="WARNING",
        timestamp="1970-01-01T00:02:03.456Z",
        rejected=(SECRETS[0], "hostile", "AssertionError", "keys", "getitem"),
    )


def test_invalid_records_preserve_safe_metadata_per_record() -> None:
    formatter = WorkerJsonFormatter()

    first = logging.LogRecord(
        name="worker.alpha",
        level=logging.WARNING,
        pathname=__file__,
        lineno=1,
        msg="first " + SECRETS[0],
        args=(),
        exc_info=None,
    )
    first.created = 1.0
    first.event = "worker.job.started"
    first.event_data = {"worker_id": "bad/id", "repository_source": "private-a"}

    second = logging.LogRecord(
        name="worker.beta",
        level=logging.ERROR,
        pathname=__file__,
        lineno=2,
        msg="second " + SECRETS[1],
        args=(),
        exc_info=None,
    )
    second.created = 2.5
    second.event = "not valid"
    second.event_data = ["not-a-dict"]

    first_output = formatter.format(first) + "\n"
    second_output = formatter.format(second) + "\n"

    first_event = _assert_only_safe_fallback(
        io.StringIO(first_output),
        logger_name="worker.alpha",
        level="WARNING",
        timestamp="1970-01-01T00:00:01.000Z",
        rejected=(SECRETS[0], "repository_source", "private-a", "bad/id"),
    )
    second_event = _assert_only_safe_fallback(
        io.StringIO(second_output),
        logger_name="worker.beta",
        level="ERROR",
        timestamp="1970-01-01T00:00:02.500Z",
        rejected=(SECRETS[1], "not-a-dict", "not valid"),
    )

    assert first_event["timestamp"] != second_event["timestamp"]
    assert first_event["logger"] != second_event["logger"]
    assert first_event["level"] != second_event["level"]


@pytest.mark.parametrize(
    ("name", "expected_name"),
    [
        (None, "unknown"),
        ("", "unknown"),
        ("has space", "unknown"),
        ("bad/name", "unknown"),
        (SECRETS[0], "unknown"),
        (123, "unknown"),
    ],
)
def test_invalid_logger_name_uses_safe_default(
    name: object, expected_name: str
) -> None:
    formatter = WorkerJsonFormatter()
    record = logging.LogRecord(
        name="worker.valid",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="secret " + SECRETS[0],
        args=(),
        exc_info=None,
    )
    record.name = name  # type: ignore[assignment]
    record.created = 10.0
    record.event = "worker.job.started"
    record.event_data = {"worker_id": "bad/id"}

    _assert_only_safe_fallback(
        io.StringIO(formatter.format(record) + "\n"),
        logger_name=expected_name,
        level="INFO",
        timestamp="1970-01-01T00:00:10.000Z",
        rejected=(SECRETS[0], "bad/id"),
    )


@pytest.mark.parametrize("levelname", [None, "", "INFOX", "warning", 20, SECRETS[0]])
def test_invalid_level_name_uses_safe_default(levelname: object) -> None:
    formatter = WorkerJsonFormatter()
    record = logging.LogRecord(
        name="worker.meta",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="secret " + SECRETS[0],
        args=(),
        exc_info=None,
    )
    record.levelname = levelname  # type: ignore[assignment]
    record.created = 10.0
    record.event = "worker.job.started"
    record.event_data = {"worker_id": "bad/id"}

    _assert_only_safe_fallback(
        io.StringIO(formatter.format(record) + "\n"),
        logger_name="worker.meta",
        level="UNKNOWN",
        timestamp="1970-01-01T00:00:10.000Z",
        rejected=(SECRETS[0], "bad/id"),
    )


@pytest.mark.parametrize(
    "created",
    [True, False, "123", None, float("nan"), float("inf"), float("-inf"), object()],
)
def test_invalid_timestamp_uses_safe_default(created: object) -> None:
    formatter = WorkerJsonFormatter()
    record = logging.LogRecord(
        name="worker.meta",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="secret " + SECRETS[0],
        args=(),
        exc_info=None,
    )
    record.created = created  # type: ignore[assignment]
    record.event = "worker.job.started"
    record.event_data = {"worker_id": "bad/id"}

    _assert_only_safe_fallback(
        io.StringIO(formatter.format(record) + "\n"),
        logger_name="worker.meta",
        level="INFO",
        timestamp="1970-01-01T00:00:00.000Z",
        rejected=(SECRETS[0], "bad/id"),
    )


def test_invalid_metadata_fallback_is_deterministic_for_identical_metadata() -> None:
    formatter = WorkerJsonFormatter()
    make = lambda: logging.LogRecord(
        name="bad name",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="secret " + SECRETS[0],
        args=(),
        exc_info=None,
    )
    first = make()
    first.name = "bad name"
    first.levelname = "BAD"
    first.created = True
    first.event = "worker.job.started"
    first.event_data = {"worker_id": "bad/id"}

    second = make()
    second.name = "bad name"
    second.levelname = "BAD"
    second.created = False
    second.event = "worker.job.started"
    second.event_data = {"worker_id": "bad/id", "payload": SECRETS[1]}

    first_output = formatter.format(first)
    second_output = formatter.format(second)

    assert first_output == second_output
    _assert_only_safe_fallback(
        io.StringIO(first_output + "\n"),
        logger_name="unknown",
        level="UNKNOWN",
        timestamp="1970-01-01T00:00:00.000Z",
        rejected=(SECRETS[0], SECRETS[1], "bad/id", "payload"),
    )


def test_invalid_record_security_regression_does_not_leak_sensitive_values() -> None:
    formatter = WorkerJsonFormatter()
    record = logging.LogRecord(
        name=WORKER_LOGGER_NAME,
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="message with " + SECRETS[0],
        args=(SECRETS[1],),
        exc_info=None,
    )
    record.created = 5.0
    record.event = "worker.job.started"
    record.event_data = {
        "worker_id": "worker-1",
        "repository_source": "https://github.com/acme/private",
        "lease_token": LEASE_TOKEN,
        "payload": '{"secret": "' + SECRETS[2] + '"}',
        "token": SECRETS[3],
    }
    try:
        raise RuntimeError("boom " + SECRETS[4])
    except RuntimeError:
        record.exc_info = sys.exc_info()

    output = formatter.format(record) + "\n"

    _assert_only_safe_fallback(
        io.StringIO(output),
        logger_name=WORKER_LOGGER_NAME,
        level="ERROR",
        timestamp="1970-01-01T00:00:05.000Z",
        rejected=(
            "repository_source",
            "lease_token",
            "payload",
            "token",
            LEASE_TOKEN,
            "boom",
            "Traceback",
            "private",
            *SECRETS,
        ),
    )
