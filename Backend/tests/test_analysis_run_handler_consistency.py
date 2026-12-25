"""Focused Microtask 8 tests for analysis-result identity consistency.

M8 checks that the ``RepositoryAnalysisResult`` produced by M7 belongs to the
exact validated ``AnalysisRunPayload``. It performs no GitHub, database,
snapshot-storage, analysis-engine, or persistence work.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import MappingProxyType, SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from pydantic import BaseModel

from app.schemas.analysis import (
    AnalysisOutcome,
    AnalysisRequest,
    AnalysisSummary,
    RepositoryAnalysisResult,
    ToolStatus,
)
from app.schemas.job import AnalysisRunPayload
from app.schemas.repository_code import RepositoryCodeSnapshot
from app.services import (
    analysis_persistence_service,
    github_api_client,
    repository_snapshot_store,
)
from app.services.code_analysis_service import CodeAnalysisService
from app.services.code_understanding_service import CodeUnderstandingService
from app.worker import analysis_run_handler
from app.worker.errors import (
    TerminalJobError,
    validate_error_code,
    validate_error_message,
)
from app.worker.repo_snapshot_ownership import (
    validate_repo_snapshot_ownership_in_session,
)

REPO_ID = "11111111-1111-4111-8111-111111111111"
OTHER_REPO_ID = "22222222-2222-4222-8222-222222222222"
USER_ID = "33333333-3333-4333-8333-333333333333"
COMMIT_SHA = "a" * 40
OTHER_COMMIT_SHA = "b" * 40
UPPERCASE_COMMIT_SHA = "A" * 40
SECRET_LIKE_VALUE = "ghp_abcdefghijklmnopqrstuvwxyz123456"
DIGEST = "c" * 64
OUTCOMES: tuple[AnalysisOutcome, ...] = ("complete", "partial_static", "failed")
_FORBIDDEN_LEAK_FRAGMENTS = (
    REPO_ID,
    OTHER_REPO_ID,
    USER_ID,
    COMMIT_SHA,
    OTHER_COMMIT_SHA,
    UPPERCASE_COMMIT_SHA,
    SECRET_LIKE_VALUE,
    "pydantic",
    "ValidationError",
    "AttributeError",
    "TypeError",
    "model_construct",
    "repository_id",
    "commit_sha",
)


def _payload() -> AnalysisRunPayload:
    return AnalysisRunPayload.model_validate(
        {"repository_id": REPO_ID, "user_id": USER_ID, "commit_sha": COMMIT_SHA}
    )


def _result(
    *,
    outcome: Any = "complete",
    repository_id: Any = REPO_ID,
    commit_sha: Any = COMMIT_SHA,
) -> RepositoryAnalysisResult:
    started_at = datetime.now(UTC).replace(tzinfo=None)
    return RepositoryAnalysisResult(
        repository_id=repository_id,  # type: ignore[arg-type]
        github_repo_id=42,
        commit_sha=commit_sha,  # type: ignore[arg-type]
        input_digest=DIGEST,
        understanding_digest=DIGEST,
        outcome=outcome,
        findings=[],
        summary=AnalysisSummary(
            files_analyzed=1,
            files_skipped=0,
            files_errored=0,
            raw_finding_count=0,
            validated_finding_count=0,
            analyzers=[ToolStatus(name="ruff", status="ok", finding_count=0)],
            provider_name="noop",
            partial=False,
        ),
        issues=[],
        error_message=None,
        started_at=started_at,
        completed_at=started_at,
    )


def _forbid_work(monkeypatch: pytest.MonkeyPatch) -> None:
    def _unexpected(*_args, **_kwargs):
        raise AssertionError("M8 consistency check must not perform work")

    monkeypatch.setattr(github_api_client.GitHubApiClient, "get_json", _unexpected)
    monkeypatch.setattr(github_api_client.GitHubApiClient, "_send", _unexpected)
    monkeypatch.setattr(repository_snapshot_store, "get", _unexpected)
    monkeypatch.setattr(repository_snapshot_store, "save_if_absent", _unexpected)
    monkeypatch.setattr(CodeAnalysisService, "analyze", _unexpected)
    monkeypatch.setattr(
        CodeUnderstandingService, "understand_repository_code", _unexpected
    )
    monkeypatch.setattr(
        analysis_persistence_service.AnalysisPersistenceService,
        "persist_completed_result",
        _unexpected,
    )
    monkeypatch.setattr(
        analysis_persistence_service.AnalysisPersistenceService,
        "persist_failed_result",
        _unexpected,
    )
    monkeypatch.setattr(
        analysis_run_handler, "validate_analysis_run_ownership", _unexpected
    )
    monkeypatch.setattr(analysis_run_handler, "load_analysis_run_snapshot", _unexpected)
    monkeypatch.setattr(
        analysis_run_handler, "execute_analysis_run_engine", _unexpected
    )


def _assert_safe_rejection(exc_info: pytest.ExceptionInfo[TerminalJobError]) -> None:
    error = exc_info.value
    assert isinstance(error, TerminalJobError)
    assert error.code == analysis_run_handler.ANALYSIS_INPUT_INVALID_CODE
    assert error.code == "analysis_input_invalid"
    assert error.message == analysis_run_handler.ANALYSIS_INPUT_INVALID_MESSAGE
    assert error.message == "Analysis run failed."
    assert validate_error_code(error.code) == error.code
    assert validate_error_message(error.message) == error.message
    assert error.__cause__ is None
    rendered = " ".join((str(error), repr(error), error.code, error.message))
    for fragment in _FORBIDDEN_LEAK_FRAGMENTS:
        assert fragment not in rendered


def test_matching_identity_is_accepted_and_original_result_returned_by_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_work(monkeypatch)
    payload = _payload()
    result = _result()
    payload_before = payload.model_dump_json()
    result_before = result.model_dump_json()

    validated = analysis_run_handler.validate_analysis_run_result_consistency(
        payload=payload, result=result
    )

    assert validated is result
    assert payload.model_dump_json() == payload_before
    assert result.model_dump_json() == result_before


@pytest.mark.parametrize("outcome", OUTCOMES)
def test_all_engine_outcomes_accepted_when_identity_matches(
    monkeypatch: pytest.MonkeyPatch,
    outcome: str,
) -> None:
    _forbid_work(monkeypatch)
    payload = _payload()
    result = _result(outcome=outcome)

    validated = analysis_run_handler.validate_analysis_run_result_consistency(
        payload=payload, result=result
    )

    assert validated is result
    assert validated.outcome == outcome


@pytest.mark.parametrize("outcome", OUTCOMES)
def test_all_engine_outcomes_rejected_when_identity_mismatches(
    monkeypatch: pytest.MonkeyPatch,
    outcome: str,
) -> None:
    _forbid_work(monkeypatch)
    payload = _payload()
    result = _result(outcome=outcome, commit_sha=OTHER_COMMIT_SHA)
    payload_before = payload.model_dump_json()
    result_before = result.model_dump_json()

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.validate_analysis_run_result_consistency(
            payload=payload, result=result
        )

    _assert_safe_rejection(exc_info)
    assert result.model_dump_json() == result_before
    assert payload.model_dump_json() == payload_before


def test_different_repository_id_is_rejected_safely(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_work(monkeypatch)
    payload = _payload()
    result = _result(repository_id=OTHER_REPO_ID)
    result_before = result.model_dump_json()

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.validate_analysis_run_result_consistency(
            payload=payload, result=result
        )

    _assert_safe_rejection(exc_info)
    assert result.model_dump_json() == result_before


def test_different_commit_sha_is_rejected_safely(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_work(monkeypatch)
    payload = _payload()
    result = _result(commit_sha=OTHER_COMMIT_SHA)

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.validate_analysis_run_result_consistency(
            payload=payload, result=result
        )

    _assert_safe_rejection(exc_info)


def test_non_canonical_case_commit_sha_is_rejected_without_normalization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_work(monkeypatch)
    payload = _payload()
    result = RepositoryAnalysisResult.model_construct(
        **{
            **_result().model_dump(),
            "commit_sha": UPPERCASE_COMMIT_SHA,
        }
    )

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.validate_analysis_run_result_consistency(
            payload=payload, result=result
        )

    _assert_safe_rejection(exc_info)
    assert result.commit_sha == UPPERCASE_COMMIT_SHA


def test_both_identities_mismatched_is_rejected_safely(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_work(monkeypatch)
    payload = _payload()
    result = _result(repository_id=OTHER_REPO_ID, commit_sha=OTHER_COMMIT_SHA)

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.validate_analysis_run_result_consistency(
            payload=payload, result=result
        )

    _assert_safe_rejection(exc_info)


@pytest.mark.parametrize("missing_field", ["repository_id", "commit_sha"])
def test_missing_identity_field_is_rejected_safely(
    monkeypatch: pytest.MonkeyPatch,
    missing_field: str,
) -> None:
    _forbid_work(monkeypatch)
    payload = _payload()
    fields = _result().model_dump()
    del fields[missing_field]
    result = RepositoryAnalysisResult.model_construct(**fields)

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.validate_analysis_run_result_consistency(
            payload=payload, result=result
        )

    _assert_safe_rejection(exc_info)


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("repository_id", None),
        ("repository_id", 12345),
        ("repository_id", "not-a-uuid"),
        ("repository_id", f"token={SECRET_LIKE_VALUE}"),
        ("commit_sha", None),
        ("commit_sha", 12345),
        ("commit_sha", "main"),
        ("commit_sha", SECRET_LIKE_VALUE),
    ],
)
def test_malformed_or_unusable_identity_values_are_rejected_safely(
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    bad_value: Any,
) -> None:
    _forbid_work(monkeypatch)
    payload = _payload()
    fields = _result().model_dump()
    fields[field] = bad_value
    result = RepositoryAnalysisResult.model_construct(**fields)

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.validate_analysis_run_result_consistency(
            payload=payload, result=result
        )

    _assert_safe_rejection(exc_info)
    assert getattr(result, field) is bad_value  # type: ignore[comparison-overlap]


@pytest.mark.parametrize(
    "non_result",
    [
        None,
        {},
        "result",
        123,
        MappingProxyType({"repository_id": REPO_ID, "commit_sha": COMMIT_SHA}),
        _payload(),
        MagicMock(),
    ],
)
def test_non_result_objects_are_rejected_safely(
    monkeypatch: pytest.MonkeyPatch,
    non_result: Any,
) -> None:
    _forbid_work(monkeypatch)
    payload = _payload()

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.validate_analysis_run_result_consistency(
            payload=payload, result=non_result
        )

    _assert_safe_rejection(exc_info)


def test_result_spec_mock_with_unusable_identity_fields_is_rejected_safely(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_work(monkeypatch)
    payload = _payload()
    fake_result = MagicMock(spec=RepositoryAnalysisResult)
    fake_result.repository_id = MagicMock()
    fake_result.commit_sha = MagicMock()

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.validate_analysis_run_result_consistency(
            payload=payload, result=fake_result
        )

    _assert_safe_rejection(exc_info)


def test_snapshot_is_not_a_valid_analysis_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_work(monkeypatch)
    payload = _payload()
    snapshot = RepositoryCodeSnapshot.model_construct(
        repository_id=REPO_ID,
        commit_sha=COMMIT_SHA,
        github_repo_id=42,
        repository_name="demo",
        repository_full_name="acme/demo",
        files=[],
        skipped_files=[],
        total_tree_entries=0,
        selected_file_count=0,
        retrieved_file_count=0,
    )

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.validate_analysis_run_result_consistency(
            payload=payload,
            result=snapshot,  # type: ignore[arg-type]
        )

    _assert_safe_rejection(exc_info)


class _OtherIdentityModel(BaseModel):
    repository_id: str
    user_id: str
    commit_sha: str


@pytest.mark.parametrize(
    "invalid_payload",
    [
        None,
        {"repository_id": REPO_ID, "user_id": USER_ID, "commit_sha": COMMIT_SHA},
        SimpleNamespace(repository_id=REPO_ID, user_id=USER_ID, commit_sha=COMMIT_SHA),
        _OtherIdentityModel(
            repository_id=REPO_ID, user_id=USER_ID, commit_sha=COMMIT_SHA
        ),
    ],
)
def test_non_analysis_run_payload_is_rejected_safely(
    monkeypatch: pytest.MonkeyPatch,
    invalid_payload: Any,
) -> None:
    _forbid_work(monkeypatch)
    result = _result()
    result_before = result.model_dump_json()

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.validate_analysis_run_result_consistency(
            payload=invalid_payload, result=result
        )

    _assert_safe_rejection(exc_info)
    assert result.model_dump_json() == result_before


def test_m1_to_m7_functions_and_behavior_remain_unchanged() -> None:
    assert (
        analysis_run_handler.ANALYSIS_INVALID_PAYLOAD_CODE == "analysis_invalid_payload"
    )
    assert (
        analysis_run_handler.ANALYSIS_INVALID_PAYLOAD_MESSAGE == "Analysis run failed."
    )
    assert (
        analysis_run_handler.ANALYSIS_SNAPSHOT_MISSING_CODE
        == "analysis_snapshot_missing"
    )
    assert (
        analysis_run_handler.ANALYSIS_SNAPSHOT_INVALID_CODE
        == "analysis_snapshot_invalid"
    )
    assert analysis_run_handler.ANALYSIS_INPUT_INVALID_CODE == "analysis_input_invalid"
    assert analysis_run_handler.ANALYSIS_INPUT_INVALID_MESSAGE == "Analysis run failed."
    assert (
        analysis_run_handler.validate_repo_snapshot_ownership_in_session
        is validate_repo_snapshot_ownership_in_session
    )
    assert (
        analysis_run_handler.repository_snapshot_store.get
        is repository_snapshot_store.get
    )

    payload = analysis_run_handler.validate_analysis_run_payload(
        MappingProxyType(
            {"repository_id": REPO_ID, "user_id": USER_ID, "commit_sha": COMMIT_SHA}
        )
    )
    assert isinstance(payload, AnalysisRunPayload)
    understanding = CodeUnderstandingService()
    assert (
        analysis_run_handler.resolve_analysis_understanding_service(
            understanding_service=understanding
        )
        is understanding
    )

    engine_result = _result()
    engine = MagicMock(spec=CodeAnalysisService)
    engine.analyze.return_value = engine_result
    assert (
        analysis_run_handler.execute_analysis_run_engine(
            snapshot=MagicMock(spec=RepositoryCodeSnapshot), analysis_service=engine
        )
        is engine_result
    )
    engine.analyze.assert_called_once()
    assert engine.analyze.call_args.kwargs == {"request": AnalysisRequest()}

    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.validate_analysis_run_payload({"commit_sha": "main"})
    assert exc_info.value.code == analysis_run_handler.ANALYSIS_INVALID_PAYLOAD_CODE
