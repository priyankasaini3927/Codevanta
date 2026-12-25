"""Microtask 4 commit SHA contract verification for the analysis handler boundary.

The existing ``AnalysisRunPayload`` schema already validates and normalizes
``commit_sha`` (40/64 hex, uppercase normalized to lowercase). Microtask 4 adds
no competing SHA validator; these tests verify that the handler boundary
reuses that single contract, rejects non-canonical refs/SHAs with the safe
terminal ``analysis_invalid_payload`` failure, and never performs GitHub or ref
lookups.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import Any

import pytest

from app.schemas.job import AnalysisRunPayload
from app.schemas.repository_code import validate_commit_sha
from app.worker.analysis_run_handler import (
    ANALYSIS_INVALID_PAYLOAD_CODE,
    ANALYSIS_INVALID_PAYLOAD_MESSAGE,
    analysis_invalid_payload_result,
    validate_analysis_run_payload,
)
from app.worker.contracts import _PAYLOAD_MODELS, JobFailureClass, JobOutcome
from app.worker.errors import TerminalJobError

REPO_ID = "11111111-1111-4111-8111-111111111111"
USER_ID = "22222222-2222-4222-8222-222222222222"
SHA_40 = "a" * 40
SHA_64 = "f" * 64
SECRET_LIKE_SHA = "ghp_abcdefghijklmnopqrstuvwxyz123456"
_FORBIDDEN_LEAK_FRAGMENTS = (
    REPO_ID,
    USER_ID,
    SHA_40,
    SHA_64,
    SECRET_LIKE_SHA,
    "refs/heads",
    "pydantic",
    "ValidationError",
    "Field required",
    "Input should be",
    "commit_sha must be",
)


def _payload(commit_sha: Any = SHA_40) -> dict[str, Any]:
    return {"repository_id": REPO_ID, "user_id": USER_ID, "commit_sha": commit_sha}


def _forbid_github_and_ref_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import github_api_client
    from app.worker import repo_snapshot_ref_resolver

    def _unexpected(*_args, **_kwargs):
        raise AssertionError(
            "commit SHA boundary must not perform GitHub or ref lookup"
        )

    monkeypatch.setattr(github_api_client.GitHubApiClient, "get_json", _unexpected)
    monkeypatch.setattr(github_api_client.GitHubApiClient, "_send", _unexpected)
    monkeypatch.setattr(
        repo_snapshot_ref_resolver,
        "resolve_repository_default_branch_head",
        _unexpected,
    )


def _assert_safe_terminal_invalid_payload(exc: TerminalJobError) -> None:
    assert isinstance(exc, TerminalJobError)
    assert exc.code == ANALYSIS_INVALID_PAYLOAD_CODE
    assert exc.message == ANALYSIS_INVALID_PAYLOAD_MESSAGE
    assert exc.__cause__ is None
    assert exc.__suppress_context__ is True
    assert str(exc) == ANALYSIS_INVALID_PAYLOAD_MESSAGE
    for fragment in _FORBIDDEN_LEAK_FRAGMENTS:
        assert fragment not in exc.message
        assert fragment not in exc.code
        assert fragment not in str(exc)

    result = analysis_invalid_payload_result()
    assert result.outcome is JobOutcome.FAILED
    assert result.failure_class is JobFailureClass.TERMINAL
    assert result.error_code == ANALYSIS_INVALID_PAYLOAD_CODE
    assert result.error_message == ANALYSIS_INVALID_PAYLOAD_MESSAGE


def test_single_sha_contract_is_reused_without_competing_policy() -> None:
    assert _PAYLOAD_MODELS["analysis_run"] is AnalysisRunPayload
    assert validate_commit_sha(SHA_40) == SHA_40
    assert validate_commit_sha(SHA_64.upper()) == SHA_64


@pytest.mark.parametrize("sha", [SHA_40, SHA_64, SHA_40.upper(), SHA_64.upper()])
def test_canonical_40_and_64_hex_sha_accepted_without_mutation(
    sha: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forbid_github_and_ref_lookup(monkeypatch)
    raw = _payload(sha)
    frozen = MappingProxyType(raw)
    expected = validate_commit_sha(sha)

    validated = validate_analysis_run_payload(frozen)

    assert isinstance(validated, AnalysisRunPayload)
    assert validated.commit_sha == expected
    assert raw["commit_sha"] == sha
    assert dict(frozen) == raw


@pytest.mark.parametrize(
    "sha",
    [
        pytest.param("main", id="branch_name"),
        pytest.param("refs/heads/main", id="ref_path"),
        pytest.param("HEAD", id="floating_head"),
        pytest.param("origin/main", id="remote_ref"),
        pytest.param("a" * 39, id="too_short"),
        pytest.param("a" * 41, id="non_standard_41_length"),
        pytest.param("f" * 63, id="too_short_for_64"),
        pytest.param("f" * 65, id="too_long"),
        pytest.param("g" * 40, id="non_hex_40"),
        pytest.param("G" * 64, id="non_hex_uppercase_64"),
        pytest.param(SECRET_LIKE_SHA, id="secret_shaped_value"),
        pytest.param(123, id="non_string"),
        pytest.param(None, id="none_value"),
    ],
)
def test_non_canonical_or_invalid_sha_rejected_safely(
    sha: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forbid_github_and_ref_lookup(monkeypatch)
    raw = _payload(sha)
    frozen = MappingProxyType(raw)
    before = dict(frozen)

    with pytest.raises(TerminalJobError) as exc_info:
        validate_analysis_run_payload(frozen)

    _assert_safe_terminal_invalid_payload(exc_info.value)
    assert dict(frozen) == before


def test_missing_commit_sha_rejected_safely(monkeypatch: pytest.MonkeyPatch) -> None:
    _forbid_github_and_ref_lookup(monkeypatch)
    raw = {"repository_id": REPO_ID, "user_id": USER_ID}
    frozen = MappingProxyType(raw)

    with pytest.raises(TerminalJobError) as exc_info:
        validate_analysis_run_payload(frozen)

    _assert_safe_terminal_invalid_payload(exc_info.value)
    assert dict(frozen) == raw
