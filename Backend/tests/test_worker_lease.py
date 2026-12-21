"""Focused tests for the database-free lease validation contracts."""

from __future__ import annotations

import ast
from collections.abc import Callable
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

from app.core.job_lifecycle import EXECUTABLE_JOB_TYPES
from app.worker import lease as lease_module
from app.worker.contracts import JobFailureClass
from app.worker.lease import (
    ValidatedCompletionRequest,
    ValidatedFailureRequest,
    ValidatedHeartbeatRequest,
    validate_completion_request,
    validate_failure_request,
    validate_heartbeat_request,
)

NOW = datetime(2026, 1, 1, 12, 0, 0)
JOB_ID = "11111111-1111-4111-8111-111111111111"
JOB_TYPE = "analysis_run"
LEASE_TOKEN = "33333333-3333-4333-8333-333333333333"
LEASE_SECONDS = 300
ERROR_CODE = "worker_failed"
ERROR_MESSAGE = "safe failure message"

RequestFactory = Callable[..., object]


def _heartbeat(**overrides: object) -> ValidatedHeartbeatRequest:
    values: dict[str, object] = {
        "job_id": JOB_ID,
        "job_type": JOB_TYPE,
        "lease_token": LEASE_TOKEN,
        "now": NOW,
        "lease_seconds": LEASE_SECONDS,
    }
    values.update(overrides)
    return validate_heartbeat_request(**values)


def _completion(**overrides: object) -> ValidatedCompletionRequest:
    values: dict[str, object] = {
        "job_id": JOB_ID,
        "job_type": JOB_TYPE,
        "lease_token": LEASE_TOKEN,
        "now": NOW,
    }
    values.update(overrides)
    return validate_completion_request(**values)


def _failure(**overrides: object) -> ValidatedFailureRequest:
    values: dict[str, object] = {
        "job_id": JOB_ID,
        "job_type": JOB_TYPE,
        "lease_token": LEASE_TOKEN,
        "now": NOW,
        "failure_class": JobFailureClass.RETRYABLE,
        "error_code": ERROR_CODE,
        "error_message": ERROR_MESSAGE,
    }
    values.update(overrides)
    return validate_failure_request(**values)


_ALL_FACTORIES: tuple[RequestFactory, ...] = (_heartbeat, _completion, _failure)


def test_heartbeat_request_is_immutable_and_slotted() -> None:
    result = _heartbeat()

    assert isinstance(result, ValidatedHeartbeatRequest)
    assert result.job_id == JOB_ID
    assert result.job_type == JOB_TYPE
    assert result.lease_token == LEASE_TOKEN
    assert result.now is NOW
    assert result.lease_seconds == LEASE_SECONDS
    assert not hasattr(result, "__dict__")
    with pytest.raises(FrozenInstanceError):
        result.lease_seconds = 60  # type: ignore[misc]


def test_completion_request_is_immutable_and_slotted() -> None:
    result = _completion()

    assert isinstance(result, ValidatedCompletionRequest)
    assert result.job_id == JOB_ID
    assert result.job_type == JOB_TYPE
    assert result.lease_token == LEASE_TOKEN
    assert result.now is NOW
    assert not hasattr(result, "__dict__")
    with pytest.raises(FrozenInstanceError):
        result.now = NOW  # type: ignore[misc]


def test_failure_request_is_immutable_and_slotted() -> None:
    result = _failure()

    assert isinstance(result, ValidatedFailureRequest)
    assert result.job_id == JOB_ID
    assert result.job_type == JOB_TYPE
    assert result.lease_token == LEASE_TOKEN
    assert result.now is NOW
    assert result.failure_class is JobFailureClass.RETRYABLE
    assert result.error_code == ERROR_CODE
    assert result.error_message == ERROR_MESSAGE
    assert not hasattr(result, "status")
    assert not hasattr(result, "__dict__")
    with pytest.raises(FrozenInstanceError):
        result.error_code = "other_code"  # type: ignore[misc]


def test_direct_construction_normalizes_valid_values() -> None:
    heartbeat = ValidatedHeartbeatRequest(
        job_id=f"  {JOB_ID}  ",
        job_type=JOB_TYPE,
        lease_token=LEASE_TOKEN,
        now=NOW,
        lease_seconds=LEASE_SECONDS,
    )
    completion = ValidatedCompletionRequest(
        job_id=f"  {JOB_ID}  ",
        job_type=JOB_TYPE,
        lease_token=LEASE_TOKEN,
        now=NOW,
    )
    failure = ValidatedFailureRequest(
        job_id=f"  {JOB_ID}  ",
        job_type=JOB_TYPE,
        lease_token=LEASE_TOKEN,
        now=NOW,
        failure_class=JobFailureClass.TERMINAL,
        error_code="  worker.failed  ",
        error_message="  safe failure message  ",
    )

    assert heartbeat.job_id == JOB_ID
    assert heartbeat.lease_seconds == LEASE_SECONDS
    assert completion.job_id == JOB_ID
    assert failure.job_id == JOB_ID
    assert failure.failure_class is JobFailureClass.TERMINAL
    assert failure.error_code == "worker.failed"
    assert failure.error_message == "safe failure message"


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"job_id": ""}, "job_id"),
        ({"job_type": "unknown"}, "registered executable job type"),
        (
            {"lease_token": "aaaaaaaa-aaaa-1aaa-8aaa-aaaaaaaaaaaa"},
            "canonical UUID4",
        ),
        (
            {"now": datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)},
            "naive UTC datetime",
        ),
        ({"now": datetime(2026, 1, 1, 12, 0, 0, 1)}, "second precision"),
        ({"lease_seconds": True}, "lease_seconds must be an integer"),
        ({"lease_seconds": 0}, "lease_seconds must be greater than zero"),
    ],
)
def test_heartbeat_direct_construction_rejects_invalid_values(
    overrides: dict[str, object],
    match: str,
) -> None:
    values: dict[str, object] = {
        "job_id": JOB_ID,
        "job_type": JOB_TYPE,
        "lease_token": LEASE_TOKEN,
        "now": NOW,
        "lease_seconds": LEASE_SECONDS,
    }
    values.update(overrides)

    with pytest.raises((TypeError, ValueError), match=match):
        ValidatedHeartbeatRequest(**values)


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"job_id": None}, "job_id"),
        ({"job_type": "github_webhook_delivery"}, "registered executable job type"),
        ({"lease_token": None}, "canonical UUID"),
        ({"now": "2026-01-01T12:00:00"}, "now must be a datetime"),
        ({"now": datetime(2026, 1, 1, 12, 0, 0, 123456)}, "second precision"),
    ],
)
def test_completion_direct_construction_rejects_invalid_values(
    overrides: dict[str, object],
    match: str,
) -> None:
    values: dict[str, object] = {
        "job_id": JOB_ID,
        "job_type": JOB_TYPE,
        "lease_token": LEASE_TOKEN,
        "now": NOW,
    }
    values.update(overrides)

    with pytest.raises((TypeError, ValueError), match=match):
        ValidatedCompletionRequest(**values)


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"job_id": "x" * 37}, "job_id"),
        ({"job_type": 123}, "registered executable job type"),
        ({"lease_token": "not-a-uuid"}, "canonical UUID"),
        ({"now": NOW.replace(microsecond=999)}, "second precision"),
        ({"failure_class": "retryable"}, "failure_class must be a JobFailureClass"),
        ({"error_code": "ghp_abcdefghijklmnopqrstuvwxyz123456"}, "error_code"),
        ({"error_message": "x" * 501}, "error_message"),
    ],
)
def test_failure_direct_construction_rejects_invalid_values(
    overrides: dict[str, object],
    match: str,
) -> None:
    values: dict[str, object] = {
        "job_id": JOB_ID,
        "job_type": JOB_TYPE,
        "lease_token": LEASE_TOKEN,
        "now": NOW,
        "failure_class": JobFailureClass.RETRYABLE,
        "error_code": ERROR_CODE,
        "error_message": ERROR_MESSAGE,
    }
    values.update(overrides)

    with pytest.raises((TypeError, ValueError), match=match):
        ValidatedFailureRequest(**values)


def test_direct_construction_reuses_existing_validators() -> None:
    with (
        patch.object(
            lease_module,
            "_validate_job_id",
            wraps=lease_module._validate_job_id,
        ) as job_id_spy,
        patch.object(
            lease_module,
            "_validate_executable_job_type",
            wraps=lease_module._validate_executable_job_type,
        ) as job_type_spy,
        patch.object(
            lease_module,
            "_validate_lease_token",
            wraps=lease_module._validate_lease_token,
        ) as token_spy,
        patch.object(
            lease_module,
            "_validate_utc_datetime",
            wraps=lease_module._validate_utc_datetime,
        ) as datetime_spy,
        patch.object(
            lease_module,
            "_validate_lease_seconds",
            wraps=lease_module._validate_lease_seconds,
        ) as lease_seconds_spy,
        patch.object(
            lease_module,
            "_validate_failure_class",
            wraps=lease_module._validate_failure_class,
        ) as failure_class_spy,
        patch.object(
            lease_module,
            "validate_error_code",
            wraps=lease_module.validate_error_code,
        ) as error_code_spy,
        patch.object(
            lease_module,
            "validate_error_message",
            wraps=lease_module.validate_error_message,
        ) as error_message_spy,
    ):
        ValidatedHeartbeatRequest(
            job_id=JOB_ID,
            job_type=JOB_TYPE,
            lease_token=LEASE_TOKEN,
            now=NOW,
            lease_seconds=LEASE_SECONDS,
        )
        ValidatedCompletionRequest(
            job_id=JOB_ID,
            job_type=JOB_TYPE,
            lease_token=LEASE_TOKEN,
            now=NOW,
        )
        ValidatedFailureRequest(
            job_id=JOB_ID,
            job_type=JOB_TYPE,
            lease_token=LEASE_TOKEN,
            now=NOW,
            failure_class=JobFailureClass.RETRYABLE,
            error_code=ERROR_CODE,
            error_message=ERROR_MESSAGE,
        )

    assert job_id_spy.call_count == 3
    assert job_type_spy.call_count == 3
    assert token_spy.call_count == 3
    assert datetime_spy.call_count == 3
    assert lease_seconds_spy.call_count == 1
    assert failure_class_spy.call_count == 1
    assert error_code_spy.call_count == 1
    assert error_message_spy.call_count == 1


@pytest.mark.parametrize("factory", _ALL_FACTORIES)
@pytest.mark.parametrize("job_type", sorted(EXECUTABLE_JOB_TYPES))
def test_registered_executable_job_types_are_accepted(
    factory: RequestFactory,
    job_type: str,
) -> None:
    assert factory(job_type=job_type).job_type == job_type  # type: ignore[attr-defined]


@pytest.mark.parametrize("factory", _ALL_FACTORIES)
@pytest.mark.parametrize("job_type", ["", "unknown", "github_webhook_delivery"])
def test_marker_unknown_and_empty_job_types_are_rejected(
    factory: RequestFactory,
    job_type: object,
) -> None:
    with pytest.raises(ValueError, match="registered executable job type"):
        factory(job_type=job_type)


@pytest.mark.parametrize("factory", _ALL_FACTORIES)
@pytest.mark.parametrize("job_type", [None, 123, b"analysis_run", [], {}])
def test_non_string_job_types_are_rejected(
    factory: RequestFactory,
    job_type: object,
) -> None:
    with pytest.raises(ValueError, match="registered executable job type"):
        factory(job_type=job_type)


@pytest.mark.parametrize("factory", _ALL_FACTORIES)
def test_job_id_is_accepted_using_existing_validator(factory: RequestFactory) -> None:
    assert factory(job_id=f"  {JOB_ID}  ").job_id == JOB_ID  # type: ignore[attr-defined]


@pytest.mark.parametrize("factory", _ALL_FACTORIES)
@pytest.mark.parametrize("job_id", [None, "", "   ", "x" * 37, 123, True])
def test_invalid_job_ids_are_rejected(
    factory: RequestFactory,
    job_id: object,
) -> None:
    with pytest.raises(ValueError, match="job_id"):
        factory(job_id=job_id)


@pytest.mark.parametrize("factory", _ALL_FACTORIES)
def test_canonical_uuid4_lease_token_is_accepted(factory: RequestFactory) -> None:
    assert factory(lease_token=LEASE_TOKEN).lease_token == LEASE_TOKEN  # type: ignore[attr-defined]


@pytest.mark.parametrize("factory", _ALL_FACTORIES)
@pytest.mark.parametrize(
    "lease_token",
    [
        "aaaaaaaa-aaaa-1aaa-8aaa-aaaaaaaaaaaa",
        "33333333-3333-4333-8333-33333333333",
        "33333333-3333-4333-8333-3333333333333",
        "33333333-33334333-8333-333333333333",
        "33333333-3333-4333-8333-33333333333Z",
        "AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA",
    ],
)
def test_noncanonical_or_non_uuid4_lease_tokens_are_rejected(
    factory: RequestFactory,
    lease_token: object,
) -> None:
    with pytest.raises(ValueError, match="lease_token must be a canonical"):
        factory(lease_token=lease_token)


@pytest.mark.parametrize("factory", _ALL_FACTORIES)
@pytest.mark.parametrize("lease_token", [None, 123, True, [], {}])
def test_invalid_lease_token_types_are_rejected(
    factory: RequestFactory,
    lease_token: object,
) -> None:
    with pytest.raises(ValueError, match="lease_token must be a canonical"):
        factory(lease_token=lease_token)


@pytest.mark.parametrize("factory", _ALL_FACTORIES)
def test_second_precision_naive_utc_datetime_is_accepted(
    factory: RequestFactory,
) -> None:
    assert factory(now=NOW).now is NOW  # type: ignore[attr-defined]


@pytest.mark.parametrize("factory", _ALL_FACTORIES)
@pytest.mark.parametrize(
    "now",
    [
        datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC),
        datetime(
            2026,
            1,
            1,
            12,
            0,
            0,
            tzinfo=timezone(timedelta(hours=5, minutes=30)),
        ),
    ],
)
def test_timezone_aware_datetimes_are_rejected(
    factory: RequestFactory,
    now: object,
) -> None:
    with pytest.raises(ValueError, match="naive UTC datetime"):
        factory(now=now)


@pytest.mark.parametrize("factory", _ALL_FACTORIES)
@pytest.mark.parametrize(
    "now",
    [
        datetime(2026, 1, 1, 12, 0, 0, 1),
        datetime(2026, 1, 1, 12, 0, 0, 123456),
    ],
)
def test_sub_second_datetimes_are_rejected(
    factory: RequestFactory,
    now: object,
) -> None:
    with pytest.raises(ValueError, match="now must use second precision"):
        factory(now=now)


@pytest.mark.parametrize("factory", _ALL_FACTORIES)
@pytest.mark.parametrize("now", [None, "2026-01-01T12:00:00", 123, True, object()])
def test_non_datetime_values_are_rejected(
    factory: RequestFactory,
    now: object,
) -> None:
    with pytest.raises(ValueError, match="now must be a datetime"):
        factory(now=now)


@pytest.mark.parametrize("lease_seconds", [1, 300, 3600])
def test_positive_lease_duration_is_accepted(lease_seconds: int) -> None:
    assert _heartbeat(lease_seconds=lease_seconds).lease_seconds == lease_seconds


@pytest.mark.parametrize("lease_seconds", [0, -1, -300])
def test_zero_and_negative_lease_durations_are_rejected(lease_seconds: int) -> None:
    with pytest.raises(ValueError, match="lease_seconds must be greater than zero"):
        _heartbeat(lease_seconds=lease_seconds)


@pytest.mark.parametrize("lease_seconds", [True, False, 5.0, "300", None, object()])
def test_bool_and_non_integer_lease_durations_are_rejected(
    lease_seconds: object,
) -> None:
    with pytest.raises(TypeError, match="lease_seconds must be an integer"):
        _heartbeat(lease_seconds=lease_seconds)


@pytest.mark.parametrize(
    ("failure_class", "expected"),
    [
        (JobFailureClass.RETRYABLE, JobFailureClass.RETRYABLE),
        (JobFailureClass.TERMINAL, JobFailureClass.TERMINAL),
    ],
)
def test_failure_classes_are_accepted(
    failure_class: object,
    expected: JobFailureClass,
) -> None:
    assert _failure(failure_class=failure_class).failure_class is expected


@pytest.mark.parametrize(
    "failure_class",
    [None, "retryable", "terminal", True, 1, object()],
)
def test_invalid_failure_classes_are_rejected(failure_class: object) -> None:
    with pytest.raises(ValueError, match="failure_class must be a JobFailureClass"):
        _failure(failure_class=failure_class)


def test_safe_bounded_error_fields_are_trimmed_and_accepted() -> None:
    result = _failure(
        error_code="  worker.failed  ",
        error_message="  safe failure message  ",
    )

    assert result.error_code == "worker.failed"
    assert result.error_message == "safe failure message"


@pytest.mark.parametrize(
    "error_code",
    [
        None,
        "",
        "   ",
        123,
        True,
        "UPPER_CASE",
        "bad code",
        "x" * 101,
        "ghp_abcdefghijklmnopqrstuvwxyz123456",
    ],
)
def test_unsafe_or_bounded_error_codes_are_rejected(error_code: object) -> None:
    with pytest.raises(ValueError, match="error_code"):
        _failure(error_code=error_code)


@pytest.mark.parametrize(
    "error_message",
    [
        None,
        "",
        "   ",
        123,
        True,
        "x" * 501,
        "ghp_abcdefghijklmnopqrstuvwxyz123456",
    ],
)
def test_unsafe_or_bounded_error_messages_are_rejected(error_message: object) -> None:
    with pytest.raises(ValueError, match="error_message"):
        _failure(error_message=error_message)


def test_validation_reuses_existing_validators() -> None:
    with (
        patch.object(
            lease_module,
            "_validate_job_id",
            wraps=lease_module._validate_job_id,
        ) as job_id_spy,
        patch.object(
            lease_module,
            "_validate_executable_job_type",
            wraps=lease_module._validate_executable_job_type,
        ) as job_type_spy,
        patch.object(
            lease_module,
            "_validate_lease_token",
            wraps=lease_module._validate_lease_token,
        ) as token_spy,
        patch.object(
            lease_module,
            "_validate_utc_datetime",
            wraps=lease_module._validate_utc_datetime,
        ) as datetime_spy,
        patch.object(
            lease_module,
            "_validate_lease_seconds",
            wraps=lease_module._validate_lease_seconds,
        ) as lease_seconds_spy,
        patch.object(
            lease_module,
            "_validate_failure_class",
            wraps=lease_module._validate_failure_class,
        ) as failure_class_spy,
        patch.object(
            lease_module,
            "validate_error_code",
            wraps=lease_module.validate_error_code,
        ) as error_code_spy,
        patch.object(
            lease_module,
            "validate_error_message",
            wraps=lease_module.validate_error_message,
        ) as error_message_spy,
    ):
        _heartbeat()
        _completion()
        _failure()

    # Factories delegate all validation to each DTO's __post_init__.
    assert job_id_spy.call_count == 3
    assert job_type_spy.call_count == 3
    assert token_spy.call_count == 3
    assert datetime_spy.call_count == 3
    assert lease_seconds_spy.call_count == 1
    assert failure_class_spy.call_count == 1
    assert error_code_spy.call_count == 1
    assert error_message_spy.call_count == 1


def test_lease_validation_module_has_no_database_operations() -> None:
    source = Path(lease_module.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)

    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported == {"__future__", "dataclasses", "datetime", "uuid", "app"}

    forbidden_calls = {
        "commit",
        "close",
        "create_engine",
        "execute",
        "flush",
        "rollback",
        "select",
        "update",
        "uuid4",
        "uuid5",
    }
    called: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name):
            called.add(node.func.id)
        elif isinstance(node.func, ast.Attribute):
            called.add(node.func.attr)
    assert not called & forbidden_calls
