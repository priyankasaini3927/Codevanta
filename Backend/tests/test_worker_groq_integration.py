"""Offline integration tests for the worker-to-Groq execution path.

These tests exercise the real worker registry, analysis handler, engine,
provider factory, Groq provider, HTTP transport, response parser, and finding
pipeline. Only external I/O boundaries (DB reads/writes, static analyzer
subprocesses, and HTTP/sleep) are replaced with deterministic offline doubles.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.core import config as core_config
from app.core.analysis_config import AIProviderConfig
from app.core.config import Settings
from app.schemas.analysis import RawFinding, RepositoryAnalysisResult
from app.schemas.repository_code import RepositoryCodeSnapshot, RepositorySourceFile
from app.services import static_analysis_service
from app.services.ai_provider_factory import build_ai_provider
from app.services.groq_http_transport import (
    GROQ_CHAT_COMPLETIONS_URL,
    GroqHttpTransport,
)
from app.services.static_analysis_service import StaticAnalysisResult
from app.worker import analysis_run_handler as handler_module
from app.worker.bootstrap import build_worker_registry
from app.worker.contracts import (
    ClaimedJob,
    JobExecutionContext,
    JobExecutionResult,
    JobOutcome,
)

FAKE_API_KEY = "gsk_fakeIntegrationCredentialDoNotUse987654321"
FAKE_MODEL = "openai/gpt-oss-20b"
REPOSITORY_ID = "11111111-1111-4111-8111-111111111111"
USER_ID = "22222222-2222-4222-8222-222222222222"
COMMIT_SHA = "a" * 40
JOB_ID = "33333333-3333-4333-8333-333333333333"
LEASE_TOKEN = "44444444-4444-4444-8444-444444444444"
CLOCK = datetime(2026, 1, 1, 0, 0, 0)
GITHUB_REPO_ID = 424242
SOURCE = "def check():\n    value = 1\n    return value\n"
FILE_PATH = "pkg/a.py"
STATIC_TITLE = "Static ruff finding"
STATIC_RULE = "S105"
AI_TITLE = "Offline AI finding"
AI_RULE = "AI001"


@pytest.fixture(autouse=True)
def global_settings_unchanged() -> Any:
    settings = core_config.settings
    before = (
        settings.ANALYSIS_PROVIDER,
        settings.ANALYSIS_GROQ_MODEL,
        settings.ANALYSIS_MAX_FILES,
        settings.ANALYSIS_PROVIDER_MAX_RETRIES,
    )
    yield
    assert core_config.settings is settings
    assert (
        settings.ANALYSIS_PROVIDER,
        settings.ANALYSIS_GROQ_MODEL,
        settings.ANALYSIS_MAX_FILES,
        settings.ANALYSIS_PROVIDER_MAX_RETRIES,
    ) == before


@pytest.fixture(autouse=True)
def forbid_real_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("real network requests are forbidden in integration tests")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)


@pytest.fixture(autouse=True)
def forbid_real_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(_: float) -> None:
        raise AssertionError("real sleeping is forbidden in integration tests")

    monkeypatch.setattr(
        "app.services.groq_http_transport.time",
        SimpleNamespace(sleep=forbidden),
    )


def make_settings(*, max_retries: int = 0) -> Settings:
    return Settings(
        DATABASE_URL="mysql+pymysql://u:p@localhost:3306/db",
        WORKER_LEASE_SECONDS=60,
        ANALYSIS_PROVIDER="groq",
        ANALYSIS_GROQ_API_KEY=SecretStr(FAKE_API_KEY),
        ANALYSIS_GROQ_MODEL=FAKE_MODEL,
        ANALYSIS_PROVIDER_MAX_RETRIES=max_retries,
    )


def make_snapshot() -> RepositoryCodeSnapshot:
    file = RepositorySourceFile(
        repository_id=REPOSITORY_ID,
        github_repo_id=GITHUB_REPO_ID,
        repository_name="demo",
        commit_sha=COMMIT_SHA,
        file_path=FILE_PATH,
        file_name="a.py",
        file_extension=".py",
        detected_language="Python",
        file_size=len(SOURCE.encode("utf-8")),
        source_content=SOURCE,
        directory_hierarchy=["pkg"],
    )
    return RepositoryCodeSnapshot(
        repository_id=REPOSITORY_ID,
        github_repo_id=GITHUB_REPO_ID,
        repository_name="demo",
        repository_full_name="acme/demo",
        commit_sha=COMMIT_SHA,
        files=[file],
        skipped_files=[],
        total_tree_entries=3,
        selected_file_count=1,
        retrieved_file_count=1,
    )


def make_context(settings: Settings) -> JobExecutionContext:
    job = ClaimedJob(
        job_id=JOB_ID,
        job_type="analysis_run",
        payload={
            "repository_id": REPOSITORY_ID,
            "user_id": USER_ID,
            "commit_sha": COMMIT_SHA,
        },
        attempts=1,
        max_attempts=3,
        lease_token=LEASE_TOKEN,
        lease_expires_at=CLOCK + timedelta(minutes=5),
        started_at=CLOCK,
    )
    return JobExecutionContext(
        job=job,
        worker_id="groq-integration-worker",
        settings=settings,
        clock=lambda: CLOCK + timedelta(seconds=1),
        session_factory=forbidden_session_factory,
    )


def forbidden_session_factory() -> Any:
    raise AssertionError("no DB session may be opened during analysis execution")


def make_static_finding() -> StaticAnalysisResult:
    return StaticAnalysisResult(
        True,
        True,
        [
            RawFinding(
                source="ruff",
                rule_id=STATIC_RULE,
                title=STATIC_TITLE,
                description="A deterministic static finding.",
                file_path=FILE_PATH,
                line_number=2,
                severity="medium",
                category="security",
                confidence="medium",
                evidence_excerpt_redacted="value = 1",
            )
        ],
        [],
    )


def make_ai_finding_dict(**overrides: Any) -> dict[str, Any]:
    finding: dict[str, Any] = {
        "source": "ai",
        "rule_id": AI_RULE,
        "title": AI_TITLE,
        "description": "A safe deterministic AI finding.",
        "file_path": FILE_PATH,
        "line_number": 3,
        "severity": "medium",
        "category": "security",
        "confidence": "medium",
        "evidence_excerpt_redacted": "return value",
    }
    finding.update(overrides)
    return finding


def make_chat_completion(
    content: str,
    *,
    finish_reason: str = "stop",
    refusal: str | None = None,
) -> dict[str, Any]:
    return {
        "id": "chatcmpl-offline-integration",
        "object": "chat.completion",
        "created": 1730241104,
        "model": FAKE_MODEL,
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": content,
                    "refusal": refusal,
                },
                "finish_reason": finish_reason,
            }
        ],
    }


def make_success_response(findings: list[dict[str, Any]]) -> httpx.Response:
    body = make_chat_completion(json.dumps({"findings": findings}))
    return httpx.Response(
        200,
        json=body,
        request=httpx.Request("POST", GROQ_CHAT_COMPLETIONS_URL),
    )


class TransportRecorder:
    """Build real GroqHttpTransport instances backed by httpx.MockTransport."""

    def __init__(
        self,
        handler: Callable[[httpx.Request], httpx.Response],
    ) -> None:
        self.handler = handler
        self.requests: list[httpx.Request] = []
        self.sleeps: list[float] = []
        self.configs: list[AIProviderConfig] = []
        self.transports: list[GroqHttpTransport] = []
        self.clients: list[httpx.Client] = []

    def __call__(self, config: AIProviderConfig) -> GroqHttpTransport:
        self.configs.append(config)

        def client_factory() -> httpx.Client:
            client = httpx.Client(
                transport=httpx.MockTransport(self._handle),
                follow_redirects=False,
                trust_env=False,
            )
            self.clients.append(client)
            return client

        transport = GroqHttpTransport(
            config, http_client_factory=client_factory, sleep=self.sleeps.append
        )
        self.transports.append(transport)
        return transport

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.handler(request)

    def assert_all_closed(self) -> None:
        assert len(self.transports) == 1
        assert len(self.clients) == 1
        assert self.transports[0].is_closed
        assert self.clients[0].is_closed


def install_offline_boundaries(
    monkeypatch: pytest.MonkeyPatch,
    snapshot: RepositoryCodeSnapshot,
    recorder: TransportRecorder,
) -> list[RepositoryAnalysisResult]:
    """Replace only DB and static-subprocess boundaries; keep provider real."""

    persisted: list[RepositoryAnalysisResult] = []
    real_service = handler_module.CodeAnalysisService

    monkeypatch.setattr(
        handler_module, "validate_analysis_run_ownership", lambda **_: None
    )
    monkeypatch.setattr(
        handler_module, "load_analysis_run_snapshot", lambda **_: snapshot
    )
    monkeypatch.setattr(
        handler_module,
        "persist_analysis_run_result",
        lambda **kwargs: persisted.append(kwargs["result"]),
    )
    monkeypatch.setattr(
        static_analysis_service.StaticAnalysisService,
        "run",
        lambda _self, _input_data: make_static_finding(),
    )
    monkeypatch.setattr(
        handler_module,
        "CodeAnalysisService",
        lambda **kwargs: real_service(
            config=kwargs.get("config"),
            understanding_service=kwargs.get("understanding_service"),
            persistence=kwargs.get("persistence"),
            provider_factory=lambda ai: build_ai_provider(
                ai, transport_factory=recorder
            ),
        ),
    )
    return persisted


def finding_identity(
    result: RepositoryAnalysisResult,
) -> list[tuple[str, str, str, int, str]]:
    return [
        (item.source, item.rule_id, item.file_path, item.line_number or 0, item.title)
        for item in result.findings
    ]


def run_integration(
    monkeypatch: pytest.MonkeyPatch,
    recorder: TransportRecorder,
    *,
    max_retries: int = 0,
) -> tuple[JobExecutionResult, RepositoryAnalysisResult]:
    settings = make_settings(max_retries=max_retries)
    persisted = install_offline_boundaries(monkeypatch, make_snapshot(), recorder)
    handler = build_worker_registry().get_handler("analysis_run")

    job_result = handler.run(make_context(settings))

    assert len(persisted) == 1
    return job_result, persisted[0]


def test_worker_groq_valid_response_keeps_static_and_ai_findings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    duplicate_ai = make_ai_finding_dict(
        rule_id=STATIC_RULE,
        title="AI duplicate of static finding",
        description="A duplicate candidate that must lose to the static finding.",
        line_number=2,
        severity="critical",
        evidence_excerpt_redacted="value = 1",
    )
    recorder = TransportRecorder(
        lambda _request: make_success_response([duplicate_ai, make_ai_finding_dict()])
    )

    job_result, result = run_integration(monkeypatch, recorder)

    assert job_result == JobExecutionResult(outcome=JobOutcome.SUCCEEDED)
    assert result.outcome == "complete"
    assert result.summary.provider_name == "groq"
    assert result.summary.partial is False
    assert finding_identity(result) == [
        ("ruff", STATIC_RULE, FILE_PATH, 2, STATIC_TITLE),
        ("ai", AI_RULE, FILE_PATH, 3, AI_TITLE),
    ]
    static = next(item for item in result.findings if item.source == "ruff")
    assert static.final_severity == "medium"
    assert any(item.code == "duplicate_merged" for item in result.issues)
    assert not any(item.code == "provider_unavailable" for item in result.issues)
    assert len(recorder.requests) == 1
    request = recorder.requests[0]
    assert request.method == "POST"
    assert str(request.url) == GROQ_CHAT_COMPLETIONS_URL
    payload = json.loads(request.content)
    assert set(payload) == {
        "model",
        "messages",
        "response_format",
        "temperature",
        "n",
    }
    assert payload["model"] == FAKE_MODEL
    assert payload["temperature"] == 0
    assert payload["n"] == 1
    assert len(recorder.configs) == 1
    assert recorder.configs[0].provider_name == "groq"
    assert recorder.configs[0].groq_model == FAKE_MODEL
    assert recorder.configs[0].max_retries == 0
    assert recorder.sleeps == []
    recorder.assert_all_closed()


@pytest.mark.parametrize(
    ("category", "response"),
    [
        (
            "malformed_inner_json",
            make_chat_completion("{not valid json "),
        ),
        (
            "schema_invalid_finding",
            make_chat_completion(
                json.dumps(
                    {"findings": [make_ai_finding_dict(severity="catastrophic")]}
                )
            ),
        ),
        (
            "unsupported_finish_reason",
            make_chat_completion(
                json.dumps({"findings": [make_ai_finding_dict()]}),
                finish_reason="length",
            ),
        ),
        (
            "provider_refusal",
            make_chat_completion(
                json.dumps({"findings": [make_ai_finding_dict()]}),
                refusal="provider declined to answer",
            ),
        ),
    ],
    ids=[
        "malformed_inner_json",
        "schema_invalid_finding",
        "unsupported_finish_reason",
        "provider_refusal",
    ],
)
def test_worker_groq_malformed_output_is_partial_static_with_transport_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    category: str,
    response: dict[str, Any],
) -> None:
    body = response
    recorder = TransportRecorder(
        lambda _request: httpx.Response(
            200,
            json=body,
            request=httpx.Request("POST", GROQ_CHAT_COMPLETIONS_URL),
        )
    )

    job_result, result = run_integration(monkeypatch, recorder)

    assert job_result == JobExecutionResult(outcome=JobOutcome.SUCCEEDED), category
    assert result.outcome == "partial_static", category
    assert result.summary.provider_name == "groq"
    assert result.summary.partial is True
    assert any(item.code == "provider_unavailable" for item in result.issues)
    assert finding_identity(result) == [
        ("ruff", STATIC_RULE, FILE_PATH, 2, STATIC_TITLE),
    ]
    assert len(recorder.requests) == 1
    assert recorder.sleeps == []
    recorder.assert_all_closed()


def test_worker_groq_exhausted_429_is_partial_static_with_bounded_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorder = TransportRecorder(
        lambda _request: httpx.Response(
            429,
            text="rate limited",
            request=httpx.Request("POST", GROQ_CHAT_COMPLETIONS_URL),
        )
    )

    job_result, result = run_integration(monkeypatch, recorder, max_retries=1)

    assert job_result == JobExecutionResult(outcome=JobOutcome.SUCCEEDED)
    assert len(recorder.requests) == 2
    assert len(recorder.configs) == 1
    assert recorder.configs[0].max_retries == 1
    assert recorder.sleeps == [0.5]
    assert all(0.0 < delay <= 8.0 for delay in recorder.sleeps)
    assert result.outcome == "partial_static"
    assert result.summary.provider_name == "groq"
    assert result.summary.partial is True
    assert any(item.code == "provider_unavailable" for item in result.issues)
    assert finding_identity(result) == [
        ("ruff", STATIC_RULE, FILE_PATH, 2, STATIC_TITLE),
    ]
    recorder.assert_all_closed()


@pytest.mark.parametrize(
    ("category", "handler"),
    [
        (
            "http_500",
            lambda request: httpx.Response(
                500,
                text="upstream failure",
                request=request,
            ),
        ),
        (
            "remote_protocol_error",
            lambda _request: (_ for _ in ()).throw(
                httpx.RemoteProtocolError("ambiguous upstream response")
            ),
        ),
    ],
    ids=["http_500", "remote_protocol_error"],
)
def test_worker_groq_non_retryable_failures_are_not_retried(
    monkeypatch: pytest.MonkeyPatch,
    category: str,
    handler: Callable[[httpx.Request], httpx.Response],
) -> None:
    recorder = TransportRecorder(handler)

    job_result, result = run_integration(monkeypatch, recorder, max_retries=2)

    assert job_result == JobExecutionResult(outcome=JobOutcome.SUCCEEDED), category
    assert len(recorder.requests) == 1, category
    assert recorder.sleeps == []
    assert result.outcome == "partial_static"
    assert result.summary.provider_name == "groq"
    assert result.summary.partial is True
    assert any(item.code == "provider_unavailable" for item in result.issues)
    assert finding_identity(result) == [
        ("ruff", STATIC_RULE, FILE_PATH, 2, STATIC_TITLE),
    ]
    recorder.assert_all_closed()
