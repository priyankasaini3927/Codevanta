"""Focused tests for config-driven provider selection in CodeAnalysisService."""

from __future__ import annotations

import textwrap
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.core.analysis_config import (
    AIProviderConfig,
    AnalysisConfig,
    AnalysisLimits,
    StaticToolConfig,
)
from app.schemas.analysis import (
    PromptContext,
    ProviderFindingsEnvelope,
    ProviderResult,
    RawFinding,
    canonical_json,
)
from app.schemas.repository_code import RepositoryCodeSnapshot, RepositorySourceFile
from app.services import code_analysis_service as orchestration_module
from app.services.ai_provider import AIProvider, AIProviderError, NoopProvider
from app.services.ai_provider_factory import build_ai_provider
from app.services.code_analysis_service import CodeAnalysisService
from app.services.groq_http_transport import GroqHttpTransport
from app.services.groq_provider import GroqProvider
from app.services.static_analysis_service import StaticAnalysisResult

FAKE_API_KEY = "gsk_fakeWiringCredentialDoNotUse987654321"
REPOSITORY_ID = "11111111-1111-1111-1111-111111111111"
COMMIT_SHA = "a" * 40
GITHUB_REPO_ID = 424242


@pytest.fixture(autouse=True)
def forbid_real_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("real network requests are forbidden in wiring tests")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)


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


def make_config(*, groq: bool = False) -> AnalysisConfig:
    ai = (
        AIProviderConfig(
            provider_name="groq",
            groq_api_key=SecretStr(FAKE_API_KEY),
            max_retries=0,
        )
        if groq
        else AIProviderConfig()
    )
    return AnalysisConfig(
        limits=AnalysisLimits(),
        static=StaticToolConfig(),
        ai=ai,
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
        self,
        candidates: list[RawFinding] | None = None,
        *,
        error: Exception | None = None,
        requires_context: bool = False,
    ) -> None:
        self.candidates = candidates or []
        self.error = error
        self.requires_context = requires_context
        self.calls: list[tuple[PromptContext | None, Any, AIProviderConfig]] = []

    def complete_json(
        self,
        context: PromptContext | None,
        response_model: type[ProviderFindingsEnvelope],
        limits: AIProviderConfig,
    ) -> ProviderResult:
        self.calls.append((context, response_model, limits))
        if self.error is not None:
            raise self.error
        return ProviderResult(
            provider_name=self.name,
            provider_model=self.model,
            candidates=self.candidates,
        )


class RecordingPersistence:
    def __init__(self) -> None:
        self.completed: list[Any] = []
        self.failed: list[Any] = []

    def persist_completed_result(
        self, result: Any, trigger_type: str, started_at: Any
    ) -> None:
        self.completed.append(result)

    def persist_failed_result(
        self, result: Any, trigger_type: str, started_at: Any
    ) -> None:
        self.failed.append(result)


def test_default_noop_configuration_selects_noop_provider() -> None:
    config = make_config()
    service = CodeAnalysisService(config=config)

    assert isinstance(service.provider, NoopProvider)
    assert service.provider.name == "noop"
    assert service.provider.requires_context is False
    assert type(service.provider) is type(build_ai_provider(config.ai))


def test_provider_factory_seam_receives_exact_config_ai() -> None:
    config = make_config(groq=True)
    seen: list[AIProviderConfig] = []
    sentinel = NoopProvider()

    def factory(ai_config: AIProviderConfig) -> AIProvider:
        seen.append(ai_config)
        return sentinel

    service = CodeAnalysisService(config=config, provider_factory=factory)

    assert seen == [config.ai]
    assert service.provider is sentinel


def test_explicit_injected_provider_takes_priority_over_configured_groq(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = make_config(groq=True)
    injected = FakeProvider()

    def forbidden_factory(_: AIProviderConfig) -> AIProvider:
        raise AssertionError("factory must not run when provider is injected")

    def forbidden_context(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("injected noop-context provider must not build context")

    monkeypatch.setattr(
        orchestration_module, "build_minimal_context", forbidden_context
    )
    service = CodeAnalysisService(
        config=config,
        static_service=FakeStaticService(  # type: ignore[arg-type]
            StaticAnalysisResult(True, True, [], [])
        ),
        provider=injected,
        provider_factory=forbidden_factory,
    )

    assert service.provider is injected
    result = service.analyze(make_snapshot())

    assert result.outcome == "complete"
    assert len(injected.calls) == 1
    assert injected.calls[0][0] is None
    assert injected.calls[0][1] is ProviderFindingsEnvelope
    assert injected.calls[0][2] is config.ai


def test_groq_configuration_selects_groq_provider_with_exact_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = make_config(groq=True)
    seen: list[AIProviderConfig] = []

    def forbidden_client(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("constructing a provider must not create an HTTP client")

    monkeypatch.setattr(httpx, "Client", forbidden_client)

    def factory(ai_config: AIProviderConfig) -> AIProvider:
        seen.append(ai_config)
        return build_ai_provider(ai_config)

    service = CodeAnalysisService(config=config, provider_factory=factory)

    assert seen == [config.ai]
    assert isinstance(service.provider, GroqProvider)
    assert service.provider.model == config.ai.groq_model
    assert service.provider.name == "groq"
    assert service.provider.requires_context is True


def test_context_construction_receives_exactly_static_findings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    static_findings = [
        make_raw_finding("ruff", "S105"),
        make_raw_finding("bandit", "B101"),
    ]
    static_result = StaticAnalysisResult(True, True, static_findings, [])
    ai_candidates = [make_raw_finding("ai", "AI001")]
    provider = FakeProvider(ai_candidates, requires_context=True)
    config = make_config()
    calls: list[tuple[Any, Any, Any]] = []
    real_builder = orchestration_module.build_minimal_context

    def spy_builder(input_data: Any, findings: Any, limits: Any) -> PromptContext:
        calls.append((input_data, findings, limits))
        return real_builder(input_data, findings, limits)

    monkeypatch.setattr(orchestration_module, "build_minimal_context", spy_builder)

    service = CodeAnalysisService(
        config=config,
        static_service=FakeStaticService(static_result),  # type: ignore[arg-type]
        provider=provider,
    )
    result = service.analyze(make_snapshot())

    assert result.outcome == "complete"
    assert len(calls) == 1
    assert calls[0][1] == static_findings
    assert all(item.source in ("ruff", "bandit") for item in calls[0][1])
    assert calls[0][2] is config.limits
    assert len(provider.calls) == 1
    context = provider.calls[0][0]
    assert isinstance(context, PromptContext)
    assert {
        (item.source, item.rule_id, item.file_path) for item in context.static_findings
    } == {(item.source, item.rule_id, item.file_path) for item in static_findings}
    assert context.raw_finding_count == len(static_findings)
    assert "AI001" not in canonical_json(context.model_dump(mode="json"))
    assert provider.calls[0][1] is ProviderFindingsEnvelope
    assert provider.calls[0][2] is config.ai


def test_ai_findings_enter_existing_finding_pipeline() -> None:
    provider = FakeProvider([make_raw_finding("ai", "AI001")])
    persistence = RecordingPersistence()
    service = CodeAnalysisService(
        config=make_config(),
        persistence=persistence,  # type: ignore[arg-type]
        static_service=FakeStaticService(  # type: ignore[arg-type]
            StaticAnalysisResult(True, True, [], [])
        ),
        provider=provider,
    )

    result = service.analyze(make_snapshot())

    assert result.outcome == "complete"
    assert len(result.findings) == 1
    assert result.findings[0].source == "ai"
    assert result.findings[0].rule_id == "AI001"
    assert result.summary.raw_finding_count == 1
    assert result.summary.validated_finding_count == 1
    assert len(persistence.completed) == 1
    assert persistence.failed == []


def test_static_authoritative_deduplication_remains_intact() -> None:
    static_finding = make_raw_finding("ruff")
    provider = FakeProvider([make_raw_finding("ai")])
    service = CodeAnalysisService(
        config=make_config(),
        static_service=FakeStaticService(  # type: ignore[arg-type]
            StaticAnalysisResult(True, True, [static_finding], [])
        ),
        provider=provider,
    )

    result = service.analyze(make_snapshot())

    assert result.outcome == "complete"
    assert len(result.findings) == 1
    assert result.findings[0].source == "ruff"
    assert any(item.code == "duplicate_merged" for item in result.issues)


def test_provider_error_preserves_static_findings_and_partial_outcome() -> None:
    static_finding = make_raw_finding("bandit")
    provider = FakeProvider(error=AIProviderError())
    persistence = RecordingPersistence()
    service = CodeAnalysisService(
        config=make_config(),
        persistence=persistence,  # type: ignore[arg-type]
        static_service=FakeStaticService(  # type: ignore[arg-type]
            StaticAnalysisResult(True, True, [static_finding], [])
        ),
        provider=provider,
    )

    result = service.analyze(make_snapshot())

    assert result.outcome == "partial_static"
    assert result.summary.partial is True
    assert [item.source for item in result.findings] == ["bandit"]
    assert any(item.code == "provider_unavailable" for item in result.issues)
    assert len(persistence.completed) == 1


def test_unexpected_provider_exception_retains_existing_classification() -> None:
    provider = FakeProvider(error=RuntimeError("SENSITIVE_PROVIDER_EXCEPTION"))
    service = CodeAnalysisService(
        config=make_config(),
        static_service=FakeStaticService(  # type: ignore[arg-type]
            StaticAnalysisResult(True, True, [make_raw_finding("ruff")], [])
        ),
        provider=provider,
    )

    result = service.analyze(make_snapshot())

    assert result.outcome == "partial_static"
    assert [item.source for item in result.findings] == ["ruff"]
    assert any(item.code == "invalid_provider_output" for item in result.issues)
    assert "SENSITIVE_PROVIDER_EXCEPTION" not in str(result.issues)
    assert "SENSITIVE_PROVIDER_EXCEPTION" not in (result.error_message or "")


def test_static_failure_short_circuits_provider_invocation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = FakeProvider([make_raw_finding("ai", "AI001")], requires_context=True)

    def forbidden_context(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("context must not be built when both static tools fail")

    monkeypatch.setattr(
        orchestration_module, "build_minimal_context", forbidden_context
    )
    persistence = RecordingPersistence()
    service = CodeAnalysisService(
        config=make_config(),
        persistence=persistence,  # type: ignore[arg-type]
        static_service=FakeStaticService(  # type: ignore[arg-type]
            StaticAnalysisResult(False, False, [], [])
        ),
        provider=provider,
    )

    result = service.analyze(make_snapshot())

    assert result.outcome == "failed"
    assert provider.calls == []
    assert persistence.completed == []
    assert len(persistence.failed) == 1


def test_noop_never_creates_transport_or_http_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = AnalysisConfig(
        limits=AnalysisLimits(),
        static=StaticToolConfig(),
        ai=AIProviderConfig(provider_name="noop", groq_api_key=SecretStr(FAKE_API_KEY)),
    )

    def forbidden_secret(*_args: Any, **_kwargs: Any) -> str:
        raise AssertionError("noop must never access the API key")

    def forbidden_transport(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("noop must never create a Groq transport")

    def forbidden_client(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("noop must never create an HTTP client")

    def forbidden_context(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("noop must never build prompt context")

    monkeypatch.setattr(SecretStr, "get_secret_value", forbidden_secret)
    monkeypatch.setattr(GroqHttpTransport, "__init__", forbidden_transport)
    monkeypatch.setattr(httpx, "Client", forbidden_client)
    monkeypatch.setattr(
        orchestration_module, "build_minimal_context", forbidden_context
    )

    service = CodeAnalysisService(
        config=config,
        static_service=FakeStaticService(  # type: ignore[arg-type]
            StaticAnalysisResult(True, True, [], [])
        ),
    )

    result = service.analyze(make_snapshot())

    assert isinstance(service.provider, NoopProvider)
    assert result.outcome == "complete"
    assert result.summary.provider_name == "noop"
    assert result.findings == []
