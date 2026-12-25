"""Provider-interface and orchestration tests for the noop-only Day 7 engine."""

from __future__ import annotations

import textwrap
from typing import Any

import pytest
from pydantic import ValidationError

from app.core.analysis_config import (
    AIProviderConfig,
    AnalysisConfig,
    AnalysisLimits,
    StaticToolConfig,
)
from app.schemas.analysis import (
    ProviderCandidate,
    ProviderFindingsEnvelope,
    ProviderResult,
    RawFinding,
)
from app.schemas.repository_code import RepositoryCodeSnapshot, RepositorySourceFile
from app.services import code_analysis_service as orchestration_module
from app.services.ai_provider import AIProvider, NoopProvider
from app.services.code_analysis_service import CodeAnalysisService
from app.services.static_analysis_service import StaticAnalysisResult

REPOSITORY_ID = "11111111-1111-1111-1111-111111111111"
COMMIT_SHA = "a" * 40
GITHUB_REPO_ID = 424242


def make_snapshot(source: str = "print(1)\n") -> RepositoryCodeSnapshot:
    normalized = textwrap.dedent(source)
    file = RepositorySourceFile(
        repository_id=REPOSITORY_ID,
        github_repo_id=GITHUB_REPO_ID,
        repository_name="codevanta-test",
        commit_sha=COMMIT_SHA,
        file_path="pkg/a.py",
        file_name="a.py",
        file_extension=".py",
        detected_language="Python",
        file_size=len(normalized.encode("utf-8")),
        source_content=normalized,
        directory_hierarchy=["pkg"],
    )
    return RepositoryCodeSnapshot(
        repository_id=REPOSITORY_ID,
        github_repo_id=GITHUB_REPO_ID,
        repository_name="codevanta-test",
        repository_full_name="acme/codevanta-test",
        commit_sha=COMMIT_SHA,
        files=[file],
        skipped_files=[],
        total_tree_entries=3,
        selected_file_count=1,
        retrieved_file_count=1,
    )


def make_config() -> AnalysisConfig:
    return AnalysisConfig(
        limits=AnalysisLimits(),
        static=StaticToolConfig(),
        ai=AIProviderConfig(),
    )


def make_raw_finding(source: str = "ruff", rule_id: str = "S105") -> RawFinding:
    return RawFinding(
        source=source,  # type: ignore[arg-type]
        rule_id=rule_id,
        title=rule_id,
        description="A deterministic finding.",
        file_path="pkg/a.py",
        line_number=1,
        severity="medium",
        category="security",
        confidence="medium",
        evidence_excerpt_redacted="print(1)",
    )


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

    def __init__(
        self, candidates: list[RawFinding], *, unavailable: bool = False
    ) -> None:
        self.candidates = candidates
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
            candidates=self.candidates,
            unavailable=self.unavailable,
        )


class RecordingPersistence:
    def __init__(self) -> None:
        self.completed: list[Any] = []
        self.failed: list[Any] = []

    def persist_completed_result(
        self, result: Any, trigger_type: str, started_at: Any
    ) -> None:
        self.completed.append((result, trigger_type, started_at))

    def persist_failed_result(
        self, result: Any, trigger_type: str, started_at: Any
    ) -> None:
        self.failed.append((result, trigger_type, started_at))


def build_service(
    *,
    static_result: StaticAnalysisResult,
    provider: AIProvider | None = None,
    persistence: RecordingPersistence | None = None,
) -> tuple[CodeAnalysisService, FakeStaticService, RecordingPersistence]:
    static = FakeStaticService(static_result)
    persistence = persistence or RecordingPersistence()
    service = CodeAnalysisService(
        config=make_config(),
        persistence=persistence,  # type: ignore[arg-type]
        static_service=static,  # type: ignore[arg-type]
        provider=provider or NoopProvider(),
    )
    return service, static, persistence


def test_noop_provider_returns_no_candidates_and_no_prompts() -> None:
    result = NoopProvider().complete_json(
        None,
        ProviderFindingsEnvelope,
        AIProviderConfig(),
    )

    assert result.provider_name == "noop"
    assert result.candidates == []
    assert result.prompt_count == 0
    assert result.prompt_tokens_estimate == 0
    assert result.unavailable is False


def test_only_noop_provider_can_be_configured() -> None:
    with pytest.raises(ValueError):
        AIProviderConfig(provider_name="openai")  # type: ignore[arg-type]


def test_provider_candidate_schema_forces_ai_source() -> None:
    candidate = ProviderCandidate(
        rule_id="AI001",
        title="AI finding",
        description="Candidate only.",
        file_path="pkg/a.py",
        line_number=1,
        severity="low",
        category="style",
        confidence="low",
    )

    assert candidate.source == "ai"


def test_provider_result_rejects_non_ai_candidates() -> None:
    with pytest.raises(ValidationError):
        ProviderResult(
            provider_name="fake",
            candidates=[make_raw_finding(source="ruff")],
        )


def test_noop_orchestration_skips_context_construction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden_context(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("noop provider must not build prompt context")

    monkeypatch.setattr(
        orchestration_module, "build_minimal_context", forbidden_context
    )
    service, static, persistence = build_service(
        static_result=StaticAnalysisResult(True, True, [], [])
    )

    result = service.analyze(make_snapshot())

    assert result.outcome == "complete"
    assert result.findings == []
    assert static.calls == 1
    assert len(persistence.completed) == 1
    assert persistence.failed == []


def test_ai_only_candidates_cannot_produce_success() -> None:
    provider = FakeProvider([make_raw_finding(source="ai", rule_id="AI001")])
    service, _, persistence = build_service(
        static_result=StaticAnalysisResult(False, False, [], []),
        provider=provider,
    )

    result = service.analyze(make_snapshot())

    assert result.outcome == "failed"
    assert result.findings == []
    assert persistence.completed == []
    assert len(persistence.failed) == 1
    assert provider.calls == 0


def test_static_finding_is_authoritative_over_ai_candidate() -> None:
    static_finding = make_raw_finding(source="ruff")
    ai_candidate = make_raw_finding(source="ai")
    provider = FakeProvider([ai_candidate])
    service, _, persistence = build_service(
        static_result=StaticAnalysisResult(True, True, [static_finding], []),
        provider=provider,
    )

    result = service.analyze(make_snapshot())

    assert result.outcome == "complete"
    assert len(result.findings) == 1
    assert result.findings[0].source == "ruff"
    assert persistence.completed[0][0].summary.persisted_finding_count == 0


def test_partial_ai_failure_keeps_static_findings_and_succeeds() -> None:
    provider = FakeProvider([], unavailable=True)
    service, _, persistence = build_service(
        static_result=StaticAnalysisResult(
            True, True, [make_raw_finding(source="bandit")], []
        ),
        provider=provider,
    )

    result = service.analyze(make_snapshot())

    assert result.outcome == "partial_static"
    assert [item.source for item in result.findings] == ["bandit"]
    assert any(item.code == "provider_unavailable" for item in result.issues)
    assert len(persistence.completed) == 1
