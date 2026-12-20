"""Focused tests for claim request validation.

These tests are database-free: they verify that claim inputs are validated with
the existing discovery/contract rules before any claim service exists.
"""

from __future__ import annotations

import ast
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

from app.core.job_lifecycle import EXECUTABLE_JOB_TYPES
from app.worker import claim as claim_module
from app.worker.claim import ValidatedClaimRequest, validate_claim_request
from app.worker.discovery import (
    DEFAULT_DISCOVERY_LIMIT,
    MAX_DISCOVERY_LIMIT,
)

NOW = datetime(2026, 1, 1, 12, 0, 0)
WORKER_ID = "worker-01.alpha"
LEASE_SECONDS = 300


def _request(**overrides: object) -> ValidatedClaimRequest:
    values: dict[str, object] = {
        "now": NOW,
        "worker_id": WORKER_ID,
        "lease_seconds": LEASE_SECONDS,
        "limit": DEFAULT_DISCOVERY_LIMIT,
        "job_type": None,
    }
    values.update(overrides)
    return validate_claim_request(**values)


def test_valid_claim_request_returns_immutable_validated_dto() -> None:
    result = _request()

    assert isinstance(result, ValidatedClaimRequest)
    assert result.now is NOW
    assert result.worker_id == WORKER_ID
    assert result.lease_seconds == LEASE_SECONDS
    assert result.limit == DEFAULT_DISCOVERY_LIMIT
    assert result.job_type is None
    assert not hasattr(result, "__dict__")
    with pytest.raises(FrozenInstanceError):
        result.worker_id = "other-worker"  # type: ignore[misc]


@pytest.mark.parametrize(
    "value",
    [NOW, datetime(2026, 1, 1, 0, 0, 0, 123456)],
)
def test_naive_utc_now_is_accepted_without_conversion(value: datetime) -> None:
    assert _request(now=value).now is value


@pytest.mark.parametrize(
    "value",
    [
        datetime(2026, 1, 1, tzinfo=UTC),
        datetime(2026, 1, 1, tzinfo=timezone(timedelta(hours=5, minutes=30))),
    ],
)
def test_aware_now_is_rejected(value: datetime) -> None:
    with pytest.raises(ValueError, match="now must be a naive UTC datetime"):
        _request(now=value)


@pytest.mark.parametrize("value", [None, "2026-01-01", 123, object()])
def test_non_datetime_now_is_rejected(value: object) -> None:
    with pytest.raises(TypeError, match="now must be a naive UTC datetime"):
        _request(now=value)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("worker-1", "worker-1"),
        ("worker-01.alpha_:A", "worker-01.alpha_:A"),
        ("a" * 64, "a" * 64),
        ("  worker-1  ", "worker-1"),
    ],
)
def test_valid_worker_id_is_accepted(value: object, expected: str) -> None:
    assert _request(worker_id=value).worker_id == expected


@pytest.mark.parametrize(
    "value",
    ["", "   ", "worker 1", "worker/1", "worker@host", "a" * 65, None, 123],
)
def test_empty_or_invalid_worker_id_is_rejected(value: object) -> None:
    with pytest.raises(ValueError, match="worker_id"):
        _request(worker_id=value)


@pytest.mark.parametrize("value", [1, 300, 3600])
def test_valid_positive_lease_duration_is_accepted(value: int) -> None:
    assert _request(lease_seconds=value).lease_seconds == value


@pytest.mark.parametrize("value", [0, -1, -300])
def test_zero_and_negative_lease_duration_are_rejected(value: int) -> None:
    with pytest.raises(ValueError, match="lease_seconds must be greater than zero"):
        _request(lease_seconds=value)


@pytest.mark.parametrize("value", [True, False, 5.0, "300", None, object()])
def test_bool_and_non_integer_lease_duration_are_rejected(value: object) -> None:
    with pytest.raises(TypeError, match="lease_seconds must be an integer"):
        _request(lease_seconds=value)


@pytest.mark.parametrize("value", [1, DEFAULT_DISCOVERY_LIMIT, MAX_DISCOVERY_LIMIT])
def test_valid_batch_limits_are_accepted(value: int) -> None:
    assert _request(limit=value).limit == value


@pytest.mark.parametrize("value", [0, -1, MAX_DISCOVERY_LIMIT + 1, 1000])
def test_invalid_batch_limits_are_rejected(value: int) -> None:
    with pytest.raises(ValueError):
        _request(limit=value)


@pytest.mark.parametrize("value", [True, False])
def test_bool_batch_limit_is_rejected(value: bool) -> None:
    with pytest.raises(TypeError, match="limit must be an integer"):
        _request(limit=value)


@pytest.mark.parametrize("value", sorted(EXECUTABLE_JOB_TYPES))
def test_supported_executable_job_types_are_accepted(value: str) -> None:
    assert _request(job_type=value).job_type == value


@pytest.mark.parametrize(
    "value",
    [
        "github_webhook_delivery",
        "github_installation_claim",
        "unknown_job_type",
        "",
    ],
)
def test_unsupported_job_types_are_rejected(value: str) -> None:
    with pytest.raises(ValueError, match="registered executable job type"):
        _request(job_type=value)


@pytest.mark.parametrize("value", [123, b"analysis_run", [], {}])
def test_invalid_job_type_input_types_are_rejected(value: object) -> None:
    with pytest.raises(TypeError, match="job_type must be a string or None"):
        _request(job_type=value)


def test_none_job_type_filter_is_accepted() -> None:
    assert _request(job_type=None).job_type is None


def test_validation_reuses_existing_validators() -> None:
    with (
        patch.object(
            claim_module, "_validate_now", wraps=claim_module._validate_now
        ) as now_spy,
        patch.object(
            claim_module, "_validate_worker_id", wraps=claim_module._validate_worker_id
        ) as worker_spy,
        patch.object(
            claim_module,
            "_validate_lease_seconds",
            wraps=claim_module._validate_lease_seconds,
        ) as lease_spy,
        patch.object(
            claim_module, "_validate_limit", wraps=claim_module._validate_limit
        ) as limit_spy,
        patch.object(
            claim_module,
            "_validate_job_type_filter",
            wraps=claim_module._validate_job_type_filter,
        ) as job_type_spy,
    ):
        _request()

    assert now_spy.call_count == 1
    assert worker_spy.call_count == 1
    assert lease_spy.call_count == 1
    assert limit_spy.call_count == 1
    assert job_type_spy.call_count == 1


def test_validation_uses_discovery_batch_size_boundaries() -> None:
    assert claim_module.DEFAULT_DISCOVERY_LIMIT is DEFAULT_DISCOVERY_LIMIT

    with pytest.raises(ValueError, match="exceeds maximum allowed value"):
        _request(limit=MAX_DISCOVERY_LIMIT + 1)


def test_claim_validation_module_has_no_database_or_token_generation_imports() -> None:
    source = Path(claim_module.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)

    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported == {"__future__", "dataclasses", "datetime", "app"}

    forbidden_calls = {"uuid4", "uuid5", "create_engine", "select", "update", "Session"}
    called = {
        node.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert not called & forbidden_calls
