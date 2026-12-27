"""Focused unit tests for Day 9 / M2 pure job-to-analysis status mapping.

Covers every executable job status, fail-closed rejection of unknown or
unsupported statuses, parity with the job lifecycle registry, and compatibility
with the M1 ``AnalysisRunStatusResponse`` contract. No database, API endpoint,
or owner-scoped query behavior is exercised here.
"""

from __future__ import annotations

from datetime import datetime
from typing import get_args

import pytest

from app.core.job_lifecycle import (
    EXECUTABLE_JOB_STATUSES,
    JOB_STATUS_CANCELLED,
    JOB_STATUS_COMPLETED,
    JOB_STATUS_EXHAUSTED,
    JOB_STATUS_FAILED,
    JOB_STATUS_QUEUED,
    JOB_STATUS_RUNNING,
    JOB_STATUS_SUCCEEDED,
)
from app.schemas.analysis import AnalysisRunStatus, AnalysisRunStatusResponse
from app.services.analysis_status_service import (
    ANALYSIS_RUN_STATUS_FAILED,
    ANALYSIS_RUN_STATUS_QUEUED,
    ANALYSIS_RUN_STATUS_SUCCEEDED,
    map_job_status_to_analysis_run_status,
)

REPO_ID = "11111111-1111-4111-8111-111111111111"
COMMIT_SHA = "a" * 40


@pytest.mark.parametrize(
    ("job_status", "expected"),
    [
        pytest.param(JOB_STATUS_QUEUED, ANALYSIS_RUN_STATUS_QUEUED, id="queued"),
        pytest.param(JOB_STATUS_RUNNING, ANALYSIS_RUN_STATUS_QUEUED, id="running"),
        # ``failed`` is retryable while attempts remain, so it must not be
        # reported as a terminal negative outcome.
        pytest.param(JOB_STATUS_FAILED, ANALYSIS_RUN_STATUS_QUEUED, id="failed_retryable"),
        pytest.param(JOB_STATUS_SUCCEEDED, ANALYSIS_RUN_STATUS_SUCCEEDED, id="succeeded"),
        pytest.param(JOB_STATUS_CANCELLED, ANALYSIS_RUN_STATUS_FAILED, id="cancelled"),
        pytest.param(JOB_STATUS_EXHAUSTED, ANALYSIS_RUN_STATUS_FAILED, id="exhausted"),
    ],
)
def test_supported_job_status_maps_to_expected_analysis_status(
    job_status: str, expected: AnalysisRunStatus
) -> None:
    mapped = map_job_status_to_analysis_run_status(job_status)

    assert mapped == expected
    assert mapped in get_args(AnalysisRunStatus)


def test_mapping_covers_every_registered_executable_status() -> None:
    from app.services.analysis_status_service import (
        _JOB_STATUS_TO_ANALYSIS_STATUS,
    )

    assert set(_JOB_STATUS_TO_ANALYSIS_STATUS) == EXECUTABLE_JOB_STATUSES
    assert set(_JOB_STATUS_TO_ANALYSIS_STATUS.values()) <= set(
        get_args(AnalysisRunStatus)
    )


@pytest.mark.parametrize(
    "unsupported_status",
    [
        pytest.param(JOB_STATUS_COMPLETED, id="legacy_marker_completed"),
        pytest.param("pending", id="unknown_pending"),
        pytest.param("QUEUED", id="wrong_case"),
        pytest.param("queued ", id="padded"),
        pytest.param("", id="empty"),
        pytest.param(None, id="none"),
        pytest.param(0, id="integer"),
        pytest.param(True, id="bool"),
        pytest.param([], id="unhashable_list"),
        pytest.param({}, id="unhashable_dict"),
    ],
)
def test_unknown_or_unsupported_status_fails_closed(unsupported_status: object) -> None:
    with pytest.raises(ValueError, match="unsupported executable job status"):
        map_job_status_to_analysis_run_status(unsupported_status)  # type: ignore[arg-type]


def test_mapped_status_is_accepted_by_m1_status_response_schema() -> None:
    for job_status in EXECUTABLE_JOB_STATUSES:
        response = AnalysisRunStatusResponse(
            job_id="22222222-2222-4222-8222-222222222222",
            repository_id=REPO_ID,
            commit_sha=COMMIT_SHA,
            job_status=job_status,  # type: ignore[arg-type]
            analysis_status=map_job_status_to_analysis_run_status(job_status),
            attempts=1,
            max_attempts=3,
            created_at=datetime(2026, 1, 1, 10, 0, 0),
            started_at=None,
            completed_at=None,
        )
        assert response.analysis_status in get_args(AnalysisRunStatus)
