"""Focused tests for the Day 7 Analysis API enqueue response schema.

Covers strict/closed fields, lifecycle-aligned status and timestamp
representations, conversion from an actual enqueued ``Job`` row, and safe
rejection of inconsistent response values. No endpoint, authentication,
installation, idempotency, worker, or persistence behavior is implemented here.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, get_args
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.job_lifecycle import (
    EXECUTABLE_JOB_STATUSES,
    JOB_KIND_EXECUTABLE,
    JOB_KIND_MARKER,
    JOB_STATUS_QUEUED,
    JOB_STATUS_RUNNING,
    MAX_ATTEMPTS,
)
from app.models.job import Job
from app.schemas.analysis import (
    AnalysisJobEnqueueResponse,
    AnalysisRunRequest,
    ExecutableJobStatus,
    to_analysis_job_enqueue_response,
)
from app.schemas.common import APIResponse
from app.schemas.job import AnalysisRunPayload
from app.schemas.repository_code import validate_canonical_uuid
from app.services.job_enqueue_service import enqueue_executable_job

REPO_ID = "11111111-1111-4111-8111-111111111111"
USER_ID = "22222222-2222-4222-8222-222222222222"
COMMIT_SHA = "a" * 40
SHA256_UPPER = "B" * 64
JOB_ID = str(uuid4())
INVALID_36_CHAR_JOB_ID = "11111111-1111-4111-8111-11111111111G"
NON_CANONICAL_JOB_ID = JOB_ID.upper()
NOW = datetime(2026, 12, 26, 10, 30, 0)


def _response(**overrides: Any) -> AnalysisJobEnqueueResponse:
    values: dict[str, Any] = {
        "job_id": JOB_ID,
        "job_kind": JOB_KIND_EXECUTABLE,
        "job_type": "analysis_run",
        "status": JOB_STATUS_QUEUED,
        "repository_id": REPO_ID,
        "commit_sha": COMMIT_SHA,
        "attempts": 0,
        "max_attempts": 3,
        "available_at": NOW,
        "created_at": NOW,
        "updated_at": NOW,
    }
    values.update(overrides)
    return AnalysisJobEnqueueResponse.model_validate(values)


@pytest.fixture
def job_engine():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _disable_pysqlite_implicit_begin(dbapi_connection, _connection_record):
        dbapi_connection.isolation_level = None

    @event.listens_for(engine, "begin")
    def _emit_explicit_begin(connection):
        connection.exec_driver_sql("BEGIN")

    Job.__table__.create(engine)
    try:
        yield engine
    finally:
        engine.dispose()


def _job_row(**overrides: Any) -> Job:
    values: dict[str, Any] = {
        "id": JOB_ID,
        "job_kind": JOB_KIND_EXECUTABLE,
        "job_type": "analysis_run",
        "payload": {
            "repository_id": REPO_ID,
            "user_id": USER_ID,
            "commit_sha": COMMIT_SHA,
        },
        "status": JOB_STATUS_QUEUED,
        "attempts": 0,
        "max_attempts": 3,
        "available_at": NOW,
        "created_at": NOW,
        "updated_at": NOW,
    }
    values.update(overrides)
    return Job(**values)


def test_response_schema_is_strict_closed_and_matches_lifecycle_constants() -> None:
    config = AnalysisJobEnqueueResponse.model_config
    assert config["extra"] == "forbid"
    assert config["strict"] is True
    assert config["from_attributes"] is True
    assert set(AnalysisJobEnqueueResponse.model_fields) == {
        "job_id",
        "job_kind",
        "job_type",
        "repository_id",
        "commit_sha",
        "status",
        "attempts",
        "max_attempts",
        "available_at",
        "created_at",
        "updated_at",
    }
    assert set(get_args(ExecutableJobStatus)) == EXECUTABLE_JOB_STATUSES
    assert (
        AnalysisJobEnqueueResponse.model_fields["status"].annotation
        is ExecutableJobStatus
    )
    for required in ("job_id", "job_kind", "job_type"):
        assert AnalysisJobEnqueueResponse.model_fields[required].is_required()
    assert set(
        get_args(AnalysisJobEnqueueResponse.model_fields["job_kind"].annotation)
    ) == {JOB_KIND_EXECUTABLE}
    assert set(
        get_args(AnalysisJobEnqueueResponse.model_fields["job_type"].annotation)
    ) == {"analysis_run"}
    max_attempts_field = AnalysisJobEnqueueResponse.model_fields["max_attempts"]
    assert any(
        getattr(metadata, "le", None) == MAX_ATTEMPTS
        for metadata in max_attempts_field.metadata
    )


def test_response_carries_no_findings_or_terminal_result_fields() -> None:
    fields = set(AnalysisJobEnqueueResponse.model_fields)
    forbidden_fragments = (
        "finding",
        "result",
        "analysis_id",
        "completed_at",
        "error",
        "lease",
        "token",
        "secret",
        "idempotency",
        "user_id",
    )
    assert not any(
        fragment in field for field in fields for fragment in forbidden_fragments
    )


def test_conversion_from_real_enqueued_job_matches_persisted_state(job_engine) -> None:
    request = AnalysisRunRequest.model_validate(
        {"repository_id": REPO_ID, "commit_sha": COMMIT_SHA}
    )
    with Session(job_engine) as db:
        job = enqueue_executable_job(
            db=db,
            job_type="analysis_run",
            payload={
                "repository_id": request.repository_id,
                "user_id": USER_ID,
                "commit_sha": request.commit_sha,
            },
            idempotency_key="analysis-run:test-1",
            max_attempts=4,
        )
        response = to_analysis_job_enqueue_response(job)

        assert response.job_id == job.id
        assert response.job_kind == job.job_kind == JOB_KIND_EXECUTABLE
        assert response.job_type == job.job_type == "analysis_run"
        assert response.repository_id == request.repository_id
        assert response.commit_sha == request.commit_sha
        assert response.status == job.status == JOB_STATUS_QUEUED
        assert response.attempts == job.attempts == 0
        assert response.max_attempts == job.max_attempts == 4
        assert response.available_at == job.available_at
        assert response.created_at == job.created_at
        assert response.updated_at == job.updated_at
        assert all(
            getattr(response, name).tzinfo is None
            for name in ("available_at", "created_at", "updated_at")
        )

        envelope = APIResponse[AnalysisJobEnqueueResponse].ok(data=response)
        assert envelope.success is True
        assert envelope.error is None
        assert envelope.data == response
        dumped = envelope.model_dump(mode="json")
        assert set(dumped) == {"success", "message", "data", "error"}
        assert set(dumped["data"]) == set(AnalysisJobEnqueueResponse.model_fields)
        assert dumped["data"]["status"] == JOB_STATUS_QUEUED


@pytest.mark.parametrize("status", sorted(EXECUTABLE_JOB_STATUSES))
def test_all_executable_statuses_are_representable(status: str) -> None:
    response = _response(status=status)

    assert response.status == status
    assert response.status in EXECUTABLE_JOB_STATUSES


def test_commit_sha_normalization_matches_payload_contract() -> None:
    response = _response(commit_sha=SHA256_UPPER)

    assert response.commit_sha == SHA256_UPPER.lower()
    assert (
        response.commit_sha
        == AnalysisRunPayload.model_validate(
            {
                "repository_id": REPO_ID,
                "user_id": USER_ID,
                "commit_sha": SHA256_UPPER,
            }
        ).commit_sha
    )


def test_valid_canonical_job_uuid_is_accepted() -> None:
    response = _response(job_id=JOB_ID)

    assert response.job_id == JOB_ID
    assert response.job_id == validate_canonical_uuid(JOB_ID, field_name="job_id")


def test_invalid_36_character_job_uuid_is_rejected() -> None:
    assert len(INVALID_36_CHAR_JOB_ID) == 36

    with pytest.raises(ValidationError) as exc_info:
        _response(job_id=INVALID_36_CHAR_JOB_ID)

    assert any(
        err["loc"] == ("job_id",) and "canonical" in err["msg"]
        for err in exc_info.value.errors()
    )


def test_uppercase_non_canonical_job_uuid_is_rejected() -> None:
    assert len(NON_CANONICAL_JOB_ID) == 36

    with pytest.raises(ValidationError) as exc_info:
        _response(job_id=NON_CANONICAL_JOB_ID)

    assert any(
        err["loc"] == ("job_id",) and "canonical" in err["msg"]
        for err in exc_info.value.errors()
    )


@pytest.mark.parametrize(
    ("override", "expected_loc"),
    [
        ({"job_kind": JOB_KIND_MARKER}, "job_kind"),
        ({"job_kind": "unknown"}, "job_kind"),
        ({"job_type": "repo_snapshot_sync"}, "job_type"),
        ({"job_type": ""}, "job_type"),
    ],
    ids=["marker_kind", "unknown_kind", "wrong_type", "empty_type"],
)
def test_converter_rejects_unrelated_job_identity(
    override: dict[str, Any], expected_loc: str
) -> None:
    with pytest.raises(ValidationError) as exc_info:
        to_analysis_job_enqueue_response(_job_row(**override))

    assert any(err["loc"] == (expected_loc,) for err in exc_info.value.errors())


def test_converter_preserves_actual_status_and_timestamps() -> None:
    updated_at = NOW.replace(minute=31)
    job = _job_row(
        status=JOB_STATUS_RUNNING,
        attempts=1,
        max_attempts=5,
        updated_at=updated_at,
    )

    response = to_analysis_job_enqueue_response(job)

    assert response.job_id == job.id == JOB_ID
    assert response.job_kind == job.job_kind == JOB_KIND_EXECUTABLE
    assert response.job_type == job.job_type == "analysis_run"
    assert response.repository_id == REPO_ID
    assert response.commit_sha == COMMIT_SHA
    assert response.status == job.status == JOB_STATUS_RUNNING
    assert response.attempts == 1
    assert response.max_attempts == 5
    assert response.available_at == job.available_at == NOW
    assert response.created_at == job.created_at == NOW
    assert response.updated_at == job.updated_at == updated_at


def test_converter_validates_payload_through_analysis_run_payload() -> None:
    bad_payload = {"repository_id": REPO_ID, "commit_sha": COMMIT_SHA}

    with pytest.raises(ValidationError) as exc_info:
        to_analysis_job_enqueue_response(_job_row(payload=bad_payload))

    assert any(err["loc"] == ("user_id",) for err in exc_info.value.errors())


@pytest.mark.parametrize(
    ("field_name", "value"),
    [
        ("job_id", "not-a-uuid"),
        ("job_id", INVALID_36_CHAR_JOB_ID),
        ("job_id", NON_CANONICAL_JOB_ID),
        ("job_id", ""),
        ("job_id", 123),
        ("repository_id", "11111111-1111-4111-8111-11111111111A"),
        ("repository_id", "not-a-uuid"),
        ("repository_id", 123),
        ("commit_sha", "abc"),
        ("commit_sha", "z" * 40),
        ("commit_sha", None),
        ("job_kind", "marker"),
        ("job_type", "repo_snapshot_sync"),
        ("status", "completed"),
        ("status", "pending"),
        ("status", ""),
        ("attempts", -1),
        ("attempts", "0"),
        ("attempts", True),
        ("max_attempts", 0),
        ("max_attempts", MAX_ATTEMPTS + 1),
        ("max_attempts", "3"),
        ("max_attempts", False),
        ("available_at", NOW.replace(tzinfo=UTC)),
        ("created_at", "2026-12-26T10:30:00"),
        ("updated_at", NOW.replace(tzinfo=UTC)),
    ],
)
def test_inconsistent_response_values_are_rejected(field_name: str, value: Any) -> None:
    values: dict[str, Any] = {
        "job_id": JOB_ID,
        "job_kind": JOB_KIND_EXECUTABLE,
        "job_type": "analysis_run",
        "status": JOB_STATUS_QUEUED,
        "repository_id": REPO_ID,
        "commit_sha": COMMIT_SHA,
        "attempts": 0,
        "max_attempts": 3,
        "available_at": NOW,
        "created_at": NOW,
        "updated_at": NOW,
        field_name: value,
    }

    with pytest.raises(ValidationError) as exc_info:
        AnalysisJobEnqueueResponse.model_validate(values)

    assert exc_info.value.errors()


def test_unknown_fields_and_non_mapping_input_are_rejected() -> None:
    with pytest.raises(ValidationError):
        _response(findings=[])
    with pytest.raises(ValidationError):
        _response(analysis_result={"outcome": "complete"})
    with pytest.raises(ValidationError):
        AnalysisJobEnqueueResponse.model_validate(None)
