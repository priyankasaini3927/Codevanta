"""Focused tests for the Day 7 Analysis API request schema.

Covers strict canonical repository identity / commit SHA validation, parity
with the existing ``AnalysisRunPayload`` contract, and safe rejection of
malformed input. No endpoint, authentication, authorization, installation,
idempotency, worker, or persistence behavior is exercised here.
"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from app.schemas.analysis import AnalysisRunRequest
from app.schemas.job import AnalysisRunPayload
from app.schemas.repository_code import validate_commit_sha, validate_repository_id

REPO_ID = "11111111-1111-4111-8111-111111111111"
USER_ID = "22222222-2222-4222-8222-222222222222"
COMMIT_SHA = "a" * 40
UPPERCASE_SHA = "A" * 40
MIXED_CASE_SHA = "aA" * 20
SHA256 = "b" * 64
UPPERCASE_SHA256 = "B" * 64
MIXED_CASE_SHA256 = "bB" * 32
UPPERCASE_UUID = "11111111-1111-4111-8111-11111111111A"
NON_CANONICAL_UUID = "11111111111141118111111111111111"
SECRET_LIKE_VALUE = "ghp_abcdefghijklmnopqrstuvwxyz123456"


def _body(**overrides: Any) -> dict[str, Any]:
    return {
        "repository_id": REPO_ID,
        "commit_sha": COMMIT_SHA,
        **overrides,
    }


def test_schema_is_strict_and_closed() -> None:
    assert AnalysisRunRequest.model_config["extra"] == "forbid"
    assert AnalysisRunRequest.model_config["strict"] is True
    assert set(AnalysisRunRequest.model_fields) == {"repository_id", "commit_sha"}
    assert AnalysisRunRequest.model_fields["repository_id"].is_required()
    assert AnalysisRunRequest.model_fields["commit_sha"].is_required()


def test_valid_canonical_request_preserves_values_and_does_not_mutate_input() -> None:
    body = _body()

    request = AnalysisRunRequest.model_validate(body)

    assert request.repository_id == REPO_ID
    assert request.commit_sha == COMMIT_SHA
    assert body == _body()


@pytest.mark.parametrize(
    ("commit_sha", "expected"),
    [
        (COMMIT_SHA, COMMIT_SHA),
        (UPPERCASE_SHA, COMMIT_SHA),
        (MIXED_CASE_SHA, COMMIT_SHA),
        (SHA256, SHA256),
        (UPPERCASE_SHA256, SHA256),
        (MIXED_CASE_SHA256, SHA256),
    ],
    ids=[
        "sha1_lower",
        "sha1_upper",
        "sha1_mixed_case",
        "sha256_lower",
        "sha256_upper",
        "sha256_mixed_case",
    ],
)
def test_commit_sha_accepts_full_sha1_or_sha256_and_normalizes_case(
    commit_sha: str, expected: str
) -> None:
    request = AnalysisRunRequest.model_validate(_body(commit_sha=commit_sha))

    assert request.commit_sha == expected
    assert request.commit_sha == validate_commit_sha(commit_sha)
    assert request.repository_id == validate_repository_id(REPO_ID)


def test_validated_request_maps_directly_to_analysis_run_payload() -> None:
    request = AnalysisRunRequest.model_validate(_body(commit_sha=UPPERCASE_SHA))

    payload = AnalysisRunPayload(
        repository_id=request.repository_id,
        user_id=USER_ID,
        commit_sha=request.commit_sha,
    )

    assert payload.model_dump(mode="json") == {
        "repository_id": REPO_ID,
        "user_id": USER_ID,
        "commit_sha": COMMIT_SHA,
    }


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({"commit_sha": COMMIT_SHA}, id="missing_repository_id"),
        pytest.param({"repository_id": REPO_ID}, id="missing_commit_sha"),
        pytest.param(_body(repository_id=UPPERCASE_UUID), id="uppercase_uuid"),
        pytest.param(_body(repository_id=NON_CANONICAL_UUID), id="non_canonical_uuid"),
        pytest.param(_body(repository_id="not-a-uuid"), id="invalid_uuid"),
        pytest.param(_body(repository_id=""), id="empty_repository_id"),
        pytest.param(_body(repository_id=123), id="integer_repository_id"),
        pytest.param(_body(repository_id=True), id="bool_repository_id"),
        pytest.param(_body(repository_id=1.5), id="float_repository_id"),
        pytest.param(_body(repository_id=None), id="null_repository_id"),
        pytest.param(
            _body(repository_id="{11111111-1111-4111-8111-111111111111}"),
            id="braced_uuid",
        ),
        pytest.param(_body(repository_id=" " + REPO_ID), id="padded_uuid"),
        pytest.param(_body(commit_sha="A" * 39 + "G"), id="non_hex_commit_sha"),
        pytest.param(_body(commit_sha="A" * 63 + "G"), id="non_hex_sha256"),
        pytest.param(_body(commit_sha=" " + COMMIT_SHA), id="padded_commit_sha"),
        pytest.param(_body(commit_sha="a" * 39), id="short_sha1"),
        pytest.param(_body(commit_sha="a" * 41), id="long_sha1"),
        pytest.param(_body(commit_sha="b" * 63), id="short_sha256"),
        pytest.param(_body(commit_sha="b" * 65), id="long_sha256"),
        pytest.param(_body(commit_sha=SECRET_LIKE_VALUE), id="secret_shaped_sha"),
        pytest.param(_body(commit_sha="main"), id="branch_ref"),
        pytest.param(_body(commit_sha="HEAD"), id="floating_ref"),
        pytest.param(_body(commit_sha=""), id="empty_commit_sha"),
        pytest.param(_body(commit_sha=123), id="integer_commit_sha"),
        pytest.param(_body(commit_sha=False), id="bool_commit_sha"),
        pytest.param(_body(commit_sha=["a" * 40]), id="list_commit_sha"),
        pytest.param(_body(commit_sha={"value": COMMIT_SHA}), id="dict_commit_sha"),
        pytest.param(_body(commit_sha=None), id="null_commit_sha"),
        pytest.param(_body(user_id=USER_ID), id="extra_user_id"),
        pytest.param(_body(token=SECRET_LIKE_VALUE), id="extra_token"),
        pytest.param(
            _body(idempotency_key="analysis-run:1"), id="extra_idempotency_key"
        ),
        pytest.param(_body(trigger_type="manual"), id="extra_trigger_type"),
        pytest.param(_body(installation_id=9001), id="extra_installation_id"),
        pytest.param(None, id="non_mapping_none"),
        pytest.param([REPO_ID, COMMIT_SHA], id="non_mapping_list"),
        pytest.param("not-a-mapping", id="non_mapping_string"),
        pytest.param(42, id="non_mapping_integer"),
    ],
)
def test_malformed_requests_are_rejected(body: object) -> None:
    with pytest.raises(ValidationError) as exc_info:
        AnalysisRunRequest.model_validate(body)

    errors = exc_info.value.errors()
    assert errors
    assert all(
        err["type"]
        in {
            "missing",
            "string_type",
            "string_too_short",
            "string_too_long",
            "float_type",
            "list_type",
            "dict_type",
            "value_error",
            "extra_forbidden",
            "model_type",
        }
        for err in errors
    )

    # Mirrors app.core.exceptions.validation_exception_handler, which omits
    # submitted input values and raw ctx objects to avoid leaking secrets.
    safe_details = [
        {
            "field": ".".join(str(part) for part in err.get("loc", ())),
            "message": err.get("msg", "Invalid value."),
            "type": err.get("type", "value_error"),
        }
        for err in errors
    ]
    assert SECRET_LIKE_VALUE not in str(safe_details)
