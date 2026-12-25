"""Focused Microtask 6 tests for the analysis-run understanding DI seam.

M6 only selects the existing ``CodeUnderstandingService`` instance; it does not
execute understanding, analysis, persistence, or any I/O. These tests verify
identity preservation, default construction, and compatibility with the
existing ``CodeAnalysisService`` constructor injection seam.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from app.core.python_source_parser import PythonSourceParser
from app.services.code_analysis_service import CodeAnalysisService
from app.services.code_understanding_service import (
    CodeUnderstandingConfig,
    CodeUnderstandingService,
)
from app.worker import analysis_run_handler

REPO_ID = "11111111-1111-4111-8111-111111111111"
USER_ID = "22222222-2222-4222-8222-222222222222"
COMMIT_SHA = "a" * 40


def _forbid_downstream_work(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import (
        analysis_persistence_service,
        github_api_client,
        repository_snapshot_store,
    )

    def _unexpected(*_args, **_kwargs):
        raise AssertionError("understanding DI seam must not perform any work")

    monkeypatch.setattr(github_api_client.GitHubApiClient, "get_json", _unexpected)
    monkeypatch.setattr(github_api_client.GitHubApiClient, "_send", _unexpected)
    monkeypatch.setattr(repository_snapshot_store, "get", _unexpected)
    monkeypatch.setattr(repository_snapshot_store, "save_if_absent", _unexpected)
    monkeypatch.setattr(
        CodeUnderstandingService, "understand_repository_code", _unexpected
    )
    monkeypatch.setattr(CodeAnalysisService, "analyze", _unexpected)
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


def test_injected_understanding_service_is_returned_by_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_downstream_work(monkeypatch)
    injected = CodeUnderstandingService(
        CodeUnderstandingConfig(max_source_chars=123_456)
    )

    selected = analysis_run_handler.resolve_analysis_understanding_service(
        understanding_service=injected
    )

    assert selected is injected
    assert selected.config.max_source_chars == 123_456


def test_no_replacement_service_is_constructed_when_injected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_downstream_work(monkeypatch)
    constructions: list[Any] = []
    injected = MagicMock(spec=CodeUnderstandingService)

    def _forbidden_constructor(*_args, **_kwargs):
        constructions.append(True)
        raise AssertionError("must not construct a replacement service")

    monkeypatch.setattr(
        analysis_run_handler, "CodeUnderstandingService", _forbidden_constructor
    )

    selected = analysis_run_handler.resolve_analysis_understanding_service(
        understanding_service=injected
    )

    assert selected is injected
    assert constructions == []


def test_missing_injection_constructs_exactly_one_default_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_downstream_work(monkeypatch)
    real_class = CodeUnderstandingService
    constructions: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def _tracking_constructor(*args, **kwargs):
        constructions.append((args, kwargs))
        return real_class(*args, **kwargs)

    monkeypatch.setattr(
        analysis_run_handler, "CodeUnderstandingService", _tracking_constructor
    )

    selected = analysis_run_handler.resolve_analysis_understanding_service()

    assert isinstance(selected, real_class)
    assert len(constructions) == 1
    assert constructions[0] == ((), {})


def test_default_construction_uses_existing_constructor_with_default_dependencies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_downstream_work(monkeypatch)
    real_init = CodeUnderstandingService.__init__
    init_calls: list[tuple[Any, ...]] = []

    def _tracking_init(self, config=None, parser=None):
        init_calls.append((self, config, parser))
        real_init(self, config=config, parser=parser)

    monkeypatch.setattr(CodeUnderstandingService, "__init__", _tracking_init)

    selected = analysis_run_handler.resolve_analysis_understanding_service()

    assert isinstance(selected, CodeUnderstandingService)
    assert len(init_calls) == 1
    assert init_calls[0] == (selected, None, None)
    assert isinstance(selected.config, CodeUnderstandingConfig)
    assert isinstance(selected.parser, PythonSourceParser)


def test_resolved_default_instance_is_accepted_unchanged_by_code_analysis_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_downstream_work(monkeypatch)
    selected = analysis_run_handler.resolve_analysis_understanding_service()

    analysis_service = CodeAnalysisService(
        understanding_service=selected, persistence=None
    )

    assert analysis_service.understanding_service is selected
    assert analysis_service.persistence is None
    assert isinstance(analysis_service.understanding_service, CodeUnderstandingService)


def test_same_injected_instance_passed_into_code_analysis_service_without_replacement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_downstream_work(monkeypatch)
    injected = MagicMock(spec=CodeUnderstandingService)
    selected = analysis_run_handler.resolve_analysis_understanding_service(
        understanding_service=injected
    )

    analysis_service = CodeAnalysisService(
        understanding_service=selected, persistence=None
    )

    assert selected is injected
    assert analysis_service.understanding_service is injected
    injected.understand_repository_code.assert_not_called()


def test_no_understanding_or_analysis_method_executed_during_selection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_downstream_work(monkeypatch)
    injected = CodeUnderstandingService(CodeUnderstandingConfig())

    default_selected = analysis_run_handler.resolve_analysis_understanding_service()
    injected_selected = analysis_run_handler.resolve_analysis_understanding_service(
        understanding_service=injected
    )

    assert isinstance(default_selected, CodeUnderstandingService)
    assert injected_selected is injected


def test_no_github_database_snapshot_analysis_or_persistence_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess

    def _unexpected_subprocess(*_args, **_kwargs):
        raise AssertionError("understanding DI seam must not spawn static tools")

    monkeypatch.setattr(subprocess, "Popen", _unexpected_subprocess)
    _forbid_downstream_work(monkeypatch)

    analysis_run_handler.resolve_analysis_understanding_service()
    injected = CodeUnderstandingService()
    assert (
        analysis_run_handler.resolve_analysis_understanding_service(
            understanding_service=injected
        )
        is injected
    )


def test_m1_to_m5_boundaries_and_safe_error_codes_remain_unchanged() -> None:
    from app.schemas.job import AnalysisRunPayload
    from app.services import repository_snapshot_store
    from app.worker.errors import TerminalJobError
    from app.worker.repo_snapshot_ownership import (
        validate_repo_snapshot_ownership_in_session,
    )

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
    assert (
        analysis_run_handler.validate_repo_snapshot_ownership_in_session
        is validate_repo_snapshot_ownership_in_session
    )
    assert (
        analysis_run_handler.repository_snapshot_store.get
        is repository_snapshot_store.get
    )

    valid = analysis_run_handler.validate_analysis_run_payload(
        {"repository_id": REPO_ID, "user_id": USER_ID, "commit_sha": COMMIT_SHA}
    )
    assert isinstance(valid, AnalysisRunPayload)
    with pytest.raises(TerminalJobError) as exc_info:
        analysis_run_handler.validate_analysis_run_payload({"commit_sha": "main"})
    assert exc_info.value.code == analysis_run_handler.ANALYSIS_INVALID_PAYLOAD_CODE
