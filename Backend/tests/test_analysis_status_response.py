"""Focused tests for Day 9 / M5 initial job-status response construction.

Uses real (transient) SQLAlchemy ``AnalysisRun`` and ``Job`` model instances
without any database fixture. Covers field sourcing, response type, the M5
``analysis_status=None`` contract, and strict rejection of invalid persisted
values. Analysis-status mapping (M6), timestamps (M7), endpoints (M4/M8/M9),
and owner-scoped queries (M3) are out of scope here.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import inspect

from app.core.job_lifecycle import (
    JOB_KIND_EXECUTABLE,
    JOB_STATUS_CANCELLED,
    JOB_STATUS_EXHAUSTED,
    JOB_STATUS_FAILED,
    JOB_STATUS_QUEUED,
    JOB_STATUS_RUNNING,
    JOB_STATUS_SUCCEEDED,
    MAX_ATTEMPTS,
)
from app.models.analysis_run import AnalysisRun
from app.models.job import Job
from app.schemas.analysis import AnalysisRunStatusResponse
from app.services.analysis_status_service import build_analysis_run_status_response

JOB_ID = "55555555-5555-4555-8555-555555555555"
RUN_ID = "66666666-6666-4666-8666-666666666666"
REPO_ID = "11111111-1111-4111-8111-111111111111"
COMMIT_SHA = "a" * 40


def _job(**overrides: Any) -> Job:
    values: dict[str, Any] = {
        "id": JOB_ID,
        "job_kind": JOB_KIND_EXECUTABLE,
        "job_type": "analysis_run",
        "payload": {
            "repository_id": REPO_ID,
            "user_id": "33333333-3333-4333-8333-333333333333",
            "commit_sha": COMMIT_SHA,
        },
        "status": JOB_STATUS_QUEUED,
        "attempts": 1,
        "max_attempts": 3,
        "available_at": datetime.now(UTC).replace(tzinfo=None),
        "idempotency_key": "analysis-run:m5-test",
    }
    values.update(overrides)
    return Job(**values)


def _analysis_run(**overrides: Any) -> AnalysisRun:
    values: dict[str, Any] = {
        "id": RUN_ID,
        "job_id": JOB_ID,
        "repository_id": REPO_ID,
        "commit_sha": COMMIT_SHA,
        # Deliberately different from job.status so tests prove field sourcing.
        "status": JOB_STATUS_FAILED,
        "trigger_type": "manual",
        "started_at": None,
        "completed_at": None,
        "error_message": None,
    }
    values.update(overrides)
    return AnalysisRun(**values)


def test_builder_returns_response_with_exact_initial_field_values() -> None:
    response = build_analysis_run_status_response(_analysis_run(), _job())

    assert type(response) is AnalysisRunStatusResponse
    assert response.model_dump() == {
        "job_id": JOB_ID,
        "repository_id": REPO_ID,
        "commit_sha": COMMIT_SHA,
        "job_status": JOB_STATUS_QUEUED,
        "analysis_status": None,
        "attempts": 1,
        "max_attempts": 3,
    }


@pytest.mark.parametrize(
    "job_status",
    [
        JOB_STATUS_QUEUED,
        JOB_STATUS_RUNNING,
        JOB_STATUS_FAILED,
        JOB_STATUS_SUCCEEDED,
        JOB_STATUS_CANCELLED,
        JOB_STATUS_EXHAUSTED,
    ],
)
def test_job_status_is_copied_from_associated_job(job_status: str) -> None:
    run_status = (
        JOB_STATUS_SUCCEEDED
        if job_status != JOB_STATUS_SUCCEEDED
        else JOB_STATUS_QUEUED
    )
    run = _analysis_run(status=run_status)
    job = _job(status=job_status)

    response = build_analysis_run_status_response(run, job)

    assert response.job_status == job.status == job_status
    assert response.job_status != run.status


def test_job_id_comes_from_job_not_analysis_run_primary_key() -> None:
    assert RUN_ID != JOB_ID
    run = _analysis_run(id=RUN_ID, job_id=JOB_ID)
    job = _job(id=JOB_ID)

    response = build_analysis_run_status_response(run, job)

    assert response.job_id == job.id == JOB_ID
    assert response.job_id != run.id


def test_repository_id_and_commit_sha_come_from_analysis_run() -> None:
    other_repo_id = "22222222-2222-4222-8222-222222222222"
    other_sha = "b" * 40
    run = _analysis_run(repository_id=other_repo_id, commit_sha=other_sha)
    job = _job()

    response = build_analysis_run_status_response(run, job)

    assert response.repository_id == run.repository_id == other_repo_id
    assert response.commit_sha == run.commit_sha == other_sha


@pytest.mark.parametrize(
    ("attempts", "max_attempts"),
    [
        (0, 1),
        (1, 3),
        (3, 5),
    ],
)
def test_attempts_and_max_attempts_copied_from_job(
    attempts: int, max_attempts: int
) -> None:
    response = build_analysis_run_status_response(
        _analysis_run(), _job(attempts=attempts, max_attempts=max_attempts)
    )

    assert response.attempts == attempts
    assert response.max_attempts == max_attempts


def test_analysis_status_is_none_in_m5() -> None:
    response = build_analysis_run_status_response(
        _analysis_run(status=JOB_STATUS_SUCCEEDED),
        _job(status=JOB_STATUS_SUCCEEDED),
    )

    assert response.analysis_status is None


def test_builder_does_not_require_a_database_session() -> None:
    run = _analysis_run()
    job = _job()
    assert inspect(run).session is None
    assert inspect(job).session is None

    response = build_analysis_run_status_response(run, job)

    assert isinstance(response, AnalysisRunStatusResponse)


@pytest.mark.parametrize(
    ("job_overrides", "run_overrides", "field"),
    [
        pytest.param(
            {"status": "completed"}, {}, "job_status", id="legacy_marker_job_status"
        ),
        pytest.param({"status": "pending"}, {}, "job_status", id="unknown_job_status"),
        pytest.param({"attempts": -1}, {}, "attempts", id="negative_attempts"),
        pytest.param({"max_attempts": 0}, {}, "max_attempts", id="zero_max_attempts"),
        pytest.param(
            {"max_attempts": MAX_ATTEMPTS + 1},
            {},
            "max_attempts",
            id="max_attempts_above_bound",
        ),
        pytest.param({"attempts": "1"}, {}, "attempts", id="string_attempts"),
        pytest.param(
            {"id": "not-a-uuid"}, {}, "job_id", id="non_canonical_job_id"
        ),
        pytest.param(
            {}, {"repository_id": "not-a-uuid"}, "repository_id", id="invalid_repository_id"
        ),
        pytest.param(
            {}, {"commit_sha": "HEAD"}, "commit_sha", id="invalid_commit_sha"
        ),
    ],
)
def test_invalid_persisted_values_are_rejected_by_response_schema(
    job_overrides: dict[str, Any], run_overrides: dict[str, Any], field: str
) -> None:
    with pytest.raises(ValidationError) as exc_info:
        build_analysis_run_status_response(
            _analysis_run(**run_overrides), _job(**job_overrides)
        )

    assert any(err["loc"] == (field,) for err in exc_info.value.errors())
