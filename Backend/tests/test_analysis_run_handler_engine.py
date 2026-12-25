"""Focused Microtask 7 tests for the analysis-run Day 7 engine boundary.

M7 invokes the existing ``CodeAnalysisService.analyze()`` with the exact
snapshot loaded by M5 and the exact ``CodeUnderstandingService`` instance
resolved by M6. It does not perform persistence (M9), failure orchestration
(M10), GitHub access, or database writes.
"""

from __future__ import annotations

import subprocess
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from app.core.analysis_config import AIProviderConfig
from app.schemas.analysis import (
    AnalysisRequest,
    ProviderFindingsEnvelope,
    ProviderResult,
    RepositoryAnalysisResult,
)
from app.schemas.job import AnalysisRunPayload
from app.schemas.repository_code import RepositoryCodeSnapshot, RepositorySourceFile
from app.services import (
    analysis_persistence_service,
    github_api_client,
    repository_snapshot_store,
)
from app.services.ai_provider import AIProvider, NoopProvider
from app.services.code_analysis_service import (
    AnalysisExecutionError,
    CodeAnalysisService,
)
from app.services.code_understanding_service import (
    CodeUnderstandingConfig,
    CodeUnderstandingService,
)
from app.services.static_analysis_service import StaticAnalysisResult
from app.worker import analysis_run_handler
from app.worker.errors import TerminalJobError
from app.worker.repo_snapshot_ownership import (
    validate_repo_snapshot_ownership_in_session,
)

REPO_ID = "11111111-1111-4111-8111-111111111111"
USER_ID = "22222222-2222-4222-8222-222222222222"
COMMIT_SHA = "a" * 40
SOURCE_CONTENT = "def alpha():\n    return 1\n"
_DEFAULT_STATIC_RESULT = StaticAnalysisResult(True, True, [], [])


class FakeStaticService:
    def __init__(self, result: StaticAnalysisResult) -> None:
        self.result = result
        self.calls = 0

    def run(self, input_data: Any) -> StaticAnalysisResult:
        self.calls += 1
        return self.result


class FakeProvider(AIProvider):
    name = "fake"
    model = "fake-v1"
    requires_context = False

    def __init__(self, *, unavailable: bool = False) -> None:
        self.unavailable = unavailable
        self.calls = 0

    def complete_json(
        self,
        context: Any,
        response_model: type[ProviderFindingsEnvelope],
        limits: AIProviderConfig,
    ) -> ProviderResult:
        self.calls += 1
        return ProviderResult(
            provider_name=self.name,
            provider_model=self.model,
            candidates=[],
            unavailable=self.unavailable,
        )


def _make_snapshot() -> RepositoryCodeSnapshot:
    source_file = RepositorySourceFile(
        repository_id=REPO_ID,
        github_repo_id=42,
        repository_name="demo",
        commit_sha=COMMIT_SHA,
        file_path="sample.py",
        file_name="sample.py",
        file_extension=".py",
        detected_language="Python",
        file_size=len(SOURCE_CONTENT.encode("utf-8")),
        source_content=SOURCE_CONTENT,
        directory_hierarchy=[],
    )
    return RepositoryCodeSnapshot(
        repository_id=REPO_ID,
        github_repo_id=42,
        repository_name="demo",
        repository_full_name="acme/demo",
        commit_sha=COMMIT_SHA,
        files=[source_file],
        skipped_files=[],
        total_tree_entries=1,
        selected_file_count=1,
        retrieved_file_count=1,
    )


def _forbid_io(monkeypatch: pytest.MonkeyPatch) -> None:
    def _unexpected(*_args, **_kwargs):
        raise AssertionError("M7 engine boundary must not perform external I/O")

    monkeypatch.setattr(github_api_client.GitHubApiClient, "get_json", _unexpected)
    monkeypatch.setattr(github_api_client.GitHubApiClient, "_send", _unexpected)
    monkeypatch.setattr(repository_snapshot_store, "get", _unexpected)
    monkeypatch.setattr(repository_snapshot_store, "save_if_absent", _unexpected)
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
    monkeypatch.setattr(subprocess, "Popen", _unexpected)


def _real_service_with_controlled_dependencies(
    *,
    static_result: StaticAnalysisResult = _DEFAULT_STATIC_RESULT,
    provider: AIProvider | None = None,
    understanding_service: CodeUnderstandingService | None = None,
) -> CodeAnalysisService:
    return CodeAnalysisService(
        persistence=None,
        understanding_service=understanding_service,
        static_service=FakeStaticService(static_result),  # type: ignore[arg-type]
        provider=provider or NoopProvider(),
    )


def test_default_engine_construction_uses_existing_code_analysis_service_without_persistence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_io(monkeypatch)
    constructions: list[dict[str, Any]] = []

    def _tracking_factory(**kwargs: Any) -> CodeAnalysisService:
        constructions.append(kwargs)
        return _real_service_with_controlled_dependencies(
            understanding_service=kwargs.get("understanding_service")
        )

    monkeypatch.setattr(analysis_run_handler, "CodeAnalysisService", _tracking_factory)
    snapshot = _make_snapshot()

    result = analysis_run_handler.execute_analysis_run_engine(snapshot=snapshot)

    assert len(constructions) == 1
    assert set(constructions[0]) == {"understanding_service", "persistence"}
    assert constructions[0]["persistence"] is None
    assert isinstance(
        constructions[0]["understanding_service"], CodeUnderstandingService
    )
    assert isinstance(result, RepositoryAnalysisResult)
    assert result.outcome == "complete"


def test_m6_resolved_understanding_instance_is_injected_by_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_io(monkeypatch)
    injected = CodeUnderstandingService(
        CodeUnderstandingConfig(max_source_chars=123_456)
    )
    resolve_calls: list[Any] = []
    real_resolver = analysis_run_handler.resolve_analysis_understanding_service
    constructor_kwargs: list[dict[str, Any]] = []

    def _tracking_resolver(*, understanding_service=None):
        resolve_calls.append(understanding_service)
        return real_resolver(understanding_service=understanding_service)

    def _tracking_factory(**kwargs: Any) -> CodeAnalysisService:
        constructor_kwargs.append(kwargs)
        return _real_service_with_controlled_dependencies(
            understanding_service=kwargs.get("understanding_service")
        )

    monkeypatch.setattr(
        analysis_run_handler,
        "resolve_analysis_understanding_service",
        _tracking_resolver,
    )
    monkeypatch.setattr(analysis_run_handler, "CodeAnalysisService", _tracking_factory)

    result = analysis_run_handler.execute_analysis_run_engine(
        snapshot=_make_snapshot(), understanding_service=injected
    )

    assert resolve_calls == [injected]
    assert len(constructor_kwargs) == 1
    assert constructor_kwargs[0]["understanding_service"] is injected
    assert constructor_kwargs[0]["persistence"] is None
    assert isinstance(result, RepositoryAnalysisResult)


def test_injected_analysis_service_is_used_without_replacement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_io(monkeypatch)
    sentinel = MagicMock(spec=RepositoryAnalysisResult)
    analysis_service = MagicMock(spec=CodeAnalysisService)
    analysis_service.analyze.return_value = sentinel

    def _forbidden_constructor(*_args, **_kwargs):
        raise AssertionError("must not construct a replacement engine")

    monkeypatch.setattr(
        analysis_run_handler, "CodeAnalysisService", _forbidden_constructor
    )
    monkeypatch.setattr(
        analysis_run_handler,
        "resolve_analysis_understanding_service",
        _forbidden_constructor,
    )
    snapshot = _make_snapshot()

    result = analysis_run_handler.execute_analysis_run_engine(
        snapshot=snapshot, analysis_service=analysis_service
    )

    assert result is sentinel
    analysis_service.analyze.assert_called_once_with(
        snapshot, request=AnalysisRequest()
    )


def test_exact_m5_loaded_snapshot_object_is_passed_to_analyze(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_io(monkeypatch)
    snapshot = _make_snapshot()
    store_calls: list[tuple[Any, str, str]] = []

    class FakeSession:
        def rollback(self) -> None:
            pass

        def close(self) -> None:
            pass

    def _fake_store_get(db, repository_id: str, commit_sha: str):
        store_calls.append((db, repository_id, commit_sha))
        return snapshot

    monkeypatch.setattr(repository_snapshot_store, "get", _fake_store_get)
    analysis_service = MagicMock(spec=CodeAnalysisService)
    analysis_service.analyze.return_value = MagicMock(spec=RepositoryAnalysisResult)
    payload = AnalysisRunPayload.model_validate(
        {"repository_id": REPO_ID, "user_id": USER_ID, "commit_sha": COMMIT_SHA}
    )

    loaded = analysis_run_handler.load_analysis_run_snapshot(
        session_factory=FakeSession, payload=payload
    )
    result = analysis_run_handler.execute_analysis_run_engine(
        snapshot=loaded, analysis_service=analysis_service
    )

    assert loaded is snapshot
    assert len(store_calls) == 1
    assert store_calls[0][1:] == (REPO_ID, COMMIT_SHA)
    assert result is analysis_service.analyze.return_value
    assert analysis_service.analyze.call_args.args == (snapshot,)
    assert analysis_service.analyze.call_args.kwargs == {"request": AnalysisRequest()}


def test_understanding_executes_exactly_once_through_real_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_io(monkeypatch)
    snapshot = _make_snapshot()
    understanding = CodeUnderstandingService()
    calls: list[RepositoryCodeSnapshot] = []
    real_understand = understanding.understand_repository_code

    def _tracking_understand(input_snapshot):
        calls.append(input_snapshot)
        return real_understand(input_snapshot)

    monkeypatch.setattr(
        understanding, "understand_repository_code", _tracking_understand
    )
    service = _real_service_with_controlled_dependencies(
        understanding_service=understanding
    )
    with patch.object(service, "analyze", wraps=service.analyze) as analyze_spy:
        result = analysis_run_handler.execute_analysis_run_engine(
            snapshot=snapshot, analysis_service=service
        )

    assert result.outcome == "complete"
    assert len(calls) == 1
    assert calls[0] is snapshot
    assert analyze_spy.call_count == 1


@pytest.mark.parametrize(
    ("static_result", "provider", "expected_outcome"),
    [
        (StaticAnalysisResult(True, True, [], []), NoopProvider(), "complete"),
        (
            StaticAnalysisResult(True, True, [], []),
            FakeProvider(unavailable=True),
            "partial_static",
        ),
        (StaticAnalysisResult(False, False, [], []), NoopProvider(), "failed"),
    ],
)
def test_existing_engine_outcomes_are_preserved_without_duplicate_understanding(
    monkeypatch: pytest.MonkeyPatch,
    static_result: StaticAnalysisResult,
    provider: AIProvider,
    expected_outcome: str,
) -> None:
    _forbid_io(monkeypatch)
    snapshot = _make_snapshot()
    understanding = CodeUnderstandingService()
    understand_calls: list[Any] = []
    real_understand = understanding.understand_repository_code

    def _tracking_understand(input_snapshot):
        understand_calls.append(input_snapshot)
        return real_understand(input_snapshot)

    monkeypatch.setattr(
        understanding, "understand_repository_code", _tracking_understand
    )
    service = _real_service_with_controlled_dependencies(
        static_result=static_result,
        provider=provider,
        understanding_service=understanding,
    )
    real_analyze = service.analyze
    engine_results: list[RepositoryAnalysisResult] = []
    analyze_calls: list[tuple[Any, Any]] = []

    def _recording_analyze(input_snapshot, request=None):
        analyze_calls.append((input_snapshot, request))
        engine_result = real_analyze(input_snapshot, request=request)
        engine_results.append(engine_result)
        return engine_result

    monkeypatch.setattr(service, "analyze", _recording_analyze)
    result = analysis_run_handler.execute_analysis_run_engine(
        snapshot=snapshot, analysis_service=service
    )

    assert isinstance(result, RepositoryAnalysisResult)
    assert len(engine_results) == 1
    assert result is engine_results[0]
    assert result.outcome == expected_outcome
    assert result.repository_id == REPO_ID
    assert result.commit_sha == COMMIT_SHA
    assert len(understand_calls) == 1
    assert understand_calls[0] is snapshot
    assert analyze_calls == [(snapshot, AnalysisRequest())]


@pytest.mark.parametrize(
    "exc",
    [
        AnalysisExecutionError("analysis_failed"),
        RuntimeError("token=supersecret"),
    ],
)
def test_engine_exceptions_propagate_unchanged_without_reclassification(
    monkeypatch: pytest.MonkeyPatch,
    exc: Exception,
) -> None:
    _forbid_io(monkeypatch)
    analysis_service = MagicMock(spec=CodeAnalysisService)
    analysis_service.analyze.side_effect = exc
    snapshot = _make_snapshot()

    with pytest.raises(type(exc)) as exc_info:
        analysis_run_handler.execute_analysis_run_engine(
            snapshot=snapshot, analysis_service=analysis_service
        )

    assert exc_info.value is exc
    assert not isinstance(exc, TerminalJobError)
    analysis_service.analyze.assert_called_once_with(
        snapshot, request=AnalysisRequest()
    )


def test_engine_input_failure_result_semantics_preserved_without_leaking_details(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_io(monkeypatch)
    understanding = CodeUnderstandingService()

    def _failing_understand(_snapshot):
        raise ValueError("source contains token=supersecret")

    monkeypatch.setattr(
        understanding, "understand_repository_code", _failing_understand
    )
    service = _real_service_with_controlled_dependencies(
        understanding_service=understanding
    )

    result = analysis_run_handler.execute_analysis_run_engine(
        snapshot=_make_snapshot(), analysis_service=service
    )

    assert isinstance(result, RepositoryAnalysisResult)
    assert result.outcome == "failed"
    assert result.error_message == "analysis_input_invalid"
    assert result.findings == []
    assert "supersecret" not in str(result)
    assert "ValueError" not in str(result)
    assert service.persistence is None


def test_no_github_database_snapshot_write_or_persistence_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_io(monkeypatch)
    constructor_kwargs: list[dict[str, Any]] = []

    def _tracking_factory(**kwargs: Any) -> CodeAnalysisService:
        constructor_kwargs.append(kwargs)
        return _real_service_with_controlled_dependencies(
            understanding_service=kwargs.get("understanding_service")
        )

    monkeypatch.setattr(analysis_run_handler, "CodeAnalysisService", _tracking_factory)

    result = analysis_run_handler.execute_analysis_run_engine(snapshot=_make_snapshot())

    assert isinstance(result, RepositoryAnalysisResult)
    assert len(constructor_kwargs) == 1
    assert constructor_kwargs[0]["persistence"] is None
    assert isinstance(
        constructor_kwargs[0]["understanding_service"], CodeUnderstandingService
    )


def test_m1_to_m6_boundaries_and_safe_error_codes_remain_unchanged() -> None:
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

    understanding = CodeUnderstandingService()
    assert (
        analysis_run_handler.resolve_analysis_understanding_service(
            understanding_service=understanding
        )
        is understanding
    )
    assert isinstance(
        analysis_run_handler.resolve_analysis_understanding_service(),
        CodeUnderstandingService,
    )
