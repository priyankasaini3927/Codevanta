"""Focused Microtask 2 tests for the ``analysis_run`` payload-validation boundary.

Uses only in-memory worker contract objects; no database, GitHub, ownership,
snapshot, analysis engine, or persistence work is exercised.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import MappingProxyType
from uuid import uuid4

import pytest

from app.core.config import Settings
from app.schemas.job import AnalysisRunPayload
from app.worker.analysis_run_handler import (
    ANALYSIS_INVALID_PAYLOAD_CODE,
    ANALYSIS_INVALID_PAYLOAD_MESSAGE,
    analysis_invalid_payload_result,
    validate_analysis_run_payload,
)
from app.worker.contracts import (
    ClaimedJob,
    JobExecutionContext,
    JobFailureClass,
    JobOutcome,
)
from app.worker.errors import (
    TerminalJobError,
    validate_error_code,
    validate_error_message,
)

REPO_ID = "11111111-1111-4111-8111-111111111111"
USER_ID = "22222222-2222-4222-8222-222222222222"
COMMIT_SHA = "a" * 40
UPPERCASE_REPO_ID = "AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA"
UPPERCASE_USER_ID = "BBBBBBBB-BBBB-4BBB-8BBB-BBBBBBBBBBBB"
SECRET_LIKE_VALUE = "ghp_abcdefghijklmnopqrstuvwxyz123456"
_PROHIBITED_LEAK_FRAGMENTS = (
    REPO_ID,
    USER_ID,
    COMMIT_SHA,
    UPPERCASE_REPO_ID,
    UPPERCASE_USER_ID,
    SECRET_LIKE_VALUE,
    "pydantic",
    "ValidationError",
    "Field required",
    "extra_forbidden",
    "Input should be",
    "repository_id must be",
    "user_id must be",
    "commit_sha must be",
)


def _canonical_payload() -> dict[str, str]:
    return {"repository_id": REPO_ID, "user_id": USER_ID, "commit_sha": COMMIT_SHA}


def _context(
    payload: dict[str, object], test_settings: Settings
) -> JobExecutionContext:
    job = ClaimedJob(
        job_id=str(uuid4()),
        job_type="analysis_run",
        payload=payload,
        attempts=0,
        max_attempts=3,
        lease_token=str(uuid4()),
        lease_expires_at=datetime.now(UTC).replace(tzinfo=None),
    )
    return JobExecutionContext(
        job=job,
        worker_id="worker-1",
        settings=test_settings,
        clock=lambda: datetime.now(UTC).replace(tzinfo=None),
        session_factory=lambda: None,
    )


def test_valid_canonical_context_payload_is_accepted_without_mutation(
    test_settings: Settings,
) -> None:
    payload = _canonical_payload()
    context = _context(payload, test_settings)
    assert isinstance(context.job.payload, MappingProxyType)

    validated = validate_analysis_run_payload(context.job.payload)

    assert isinstance(validated, AnalysisRunPayload)
    assert validated.repository_id == REPO_ID
    assert validated.user_id == USER_ID
    assert validated.commit_sha == COMMIT_SHA
    assert dict(context.job.payload) == payload


def test_uppercase_hex_commit_sha_keeps_existing_schema_canonicalization() -> None:
    # Verified existing AnalysisRunPayload behavior (test_worker_contracts.py):
    # uppercase hex is normalized to lowercase by the schema, not rejected.
    payload = {**_canonical_payload(), "commit_sha": "A" * 40}

    validated = validate_analysis_run_payload(MappingProxyType(payload))

    assert isinstance(validated, AnalysisRunPayload)
    assert validated.commit_sha == COMMIT_SHA
    assert payload["commit_sha"] == "A" * 40


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param(
            {"user_id": USER_ID, "commit_sha": COMMIT_SHA},
            id="missing_repository_id",
        ),
        pytest.param(
            {"repository_id": REPO_ID, "commit_sha": COMMIT_SHA},
            id="missing_user_id",
        ),
        pytest.param(
            {"repository_id": REPO_ID, "user_id": USER_ID},
            id="missing_commit_sha",
        ),
        pytest.param(
            {**_canonical_payload(), "repository_id": UPPERCASE_REPO_ID},
            id="non_canonical_uppercase_repository_uuid",
        ),
        pytest.param(
            {**_canonical_payload(), "repository_id": "not-a-uuid"},
            id="invalid_repository_uuid",
        ),
        pytest.param(
            {**_canonical_payload(), "repository_id": 123},
            id="non_string_repository_id",
        ),
        pytest.param(
            {**_canonical_payload(), "user_id": UPPERCASE_USER_ID},
            id="non_canonical_uppercase_user_uuid",
        ),
        pytest.param(
            {**_canonical_payload(), "user_id": "not-a-uuid"},
            id="invalid_user_uuid",
        ),
        pytest.param(
            {**_canonical_payload(), "user_id": 123},
            id="non_string_user_id",
        ),
        pytest.param(
            {**_canonical_payload(), "commit_sha": "A" * 39 + "G"},
            id="malformed_uppercase_commit_sha",
        ),
        pytest.param(
            {**_canonical_payload(), "commit_sha": "A" * 39},
            id="uppercase_commit_sha_wrong_length_short",
        ),
        pytest.param(
            {**_canonical_payload(), "commit_sha": "A" * 41},
            id="uppercase_commit_sha_wrong_length_long",
        ),
        pytest.param(
            {**_canonical_payload(), "commit_sha": SECRET_LIKE_VALUE},
            id="secret_shaped_commit_sha",
        ),
        pytest.param(
            {**_canonical_payload(), "commit_sha": 123},
            id="non_string_commit_sha",
        ),
        pytest.param(
            {**_canonical_payload(), "extra_field": "unexpected"},
            id="unsupported_extra_field",
        ),
        pytest.param(None, id="non_mapping_none"),
        pytest.param("not-a-dict", id="non_mapping_string"),
        pytest.param(["a"], id="non_mapping_list"),
        pytest.param(123, id="non_mapping_integer"),
        pytest.param(
            (
                ("repository_id", REPO_ID),
                ("user_id", USER_ID),
                ("commit_sha", COMMIT_SHA),
            ),
            id="non_mapping_tuple_of_pairs",
        ),
    ],
)
def test_invalid_payloads_produce_safe_terminal_failure(
    payload: object,
) -> None:
    with pytest.raises(TerminalJobError) as exc_info:
        validate_analysis_run_payload(payload)

    exc = exc_info.value
    assert exc.code == ANALYSIS_INVALID_PAYLOAD_CODE
    assert exc.message == ANALYSIS_INVALID_PAYLOAD_MESSAGE
    assert exc.__cause__ is None
    assert exc.__suppress_context__ is True
    assert str(exc) == ANALYSIS_INVALID_PAYLOAD_MESSAGE

    for fragment in _PROHIBITED_LEAK_FRAGMENTS:
        assert fragment not in exc.message
        assert fragment not in exc.code
        assert fragment not in str(exc)

    result = analysis_invalid_payload_result()
    assert result.outcome is JobOutcome.FAILED
    assert result.failure_class is JobFailureClass.TERMINAL
    assert result.error_code == ANALYSIS_INVALID_PAYLOAD_CODE
    assert result.error_message == ANALYSIS_INVALID_PAYLOAD_MESSAGE
    assert validate_error_code(result.error_code) == ANALYSIS_INVALID_PAYLOAD_CODE
    assert (
        validate_error_message(result.error_message) == ANALYSIS_INVALID_PAYLOAD_MESSAGE
    )
    for fragment in _PROHIBITED_LEAK_FRAGMENTS:
        assert fragment not in str(result.error_code)
        assert fragment not in str(result.error_message)


def test_invalid_mapping_payload_is_not_mutated() -> None:
    payload = {**_canonical_payload(), "extra_field": "unexpected"}
    snapshot = dict(payload)

    with pytest.raises(TerminalJobError):
        validate_analysis_run_payload(MappingProxyType(payload))

    assert payload == snapshot
