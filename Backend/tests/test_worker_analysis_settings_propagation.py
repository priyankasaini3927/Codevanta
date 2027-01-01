"""Focused tests for worker-settings propagation into the analysis engine."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from pydantic import SecretStr

from app.core import config as core_config
from app.core.analysis_config import analysis_config_from_settings
from app.core.config import Settings
from app.schemas.analysis import RepositoryAnalysisResult
from app.schemas.repository_code import RepositoryCodeSnapshot, RepositorySourceFile
from app.services import code_analysis_service, static_analysis_service
from app.services.ai_provider_factory import build_ai_provider
from app.services.code_analysis_service import CodeAnalysisService
from app.services.groq_http_transport import (
    GROQ_CHAT_COMPLETIONS_URL,
    GroqHttpTransport,
)
from app.services.groq_provider import GroqProvider
from app.services.static_analysis_service import StaticAnalysisResult
from app.worker import analysis_run_handler as handler_module
from app.worker.bootstrap import build_worker_registry
from app.worker.contracts import (
    ClaimedJob,
    JobExecutionContext,
    JobExecutionResult,
    JobOutcome,
)

FAKE_API_KEY = "gsk_fakeWorkerSettingsCredentialDoNotUse987654321"
REPOSITORY_ID = "11111111-1111-4111-8111-111111111111"
USER_ID = "22222222-2222-4222-8222-222222222222"
COMMIT_SHA = "a" * 40
JOB_ID = "33333333-3333-4333-8333-333333333333"
LEASE_TOKEN = "44444444-4444-4444-8444-444444444444"
CLOCK = datetime(2026, 1, 1, 0, 0, 0)
GITHUB_REPO_ID = 424242


@pytest.fixture(autouse=True)
def forbid_real_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("real network requests are forbidden in these tests")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)


@pytest.fixture(autouse=True)
def forbid_real_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(_: float) -> None:
        raise AssertionError("real sleeping is forbidden in these tests")

    monkeypatch.setattr(
        "app.services.groq_http_transport.time",
        SimpleNamespace(sleep=forbidden),
    )


def make_settings(*, groq: bool, max_files: int = 23) -> Settings:
    return Settings(
        DATABASE_URL="mysql+pymysql://u:p@localhost:3306/db",
        WORKER_LEASE_SECONDS=60,
        ANALYSIS_PROVIDER="groq" if groq else "noop",
        ANALYSIS_GROQ_API_KEY=SecretStr(FAKE_API_KEY),
        ANALYSIS_GROQ_MODEL="openai/gpt-oss-20b",
        ANALYSIS_PROVIDER_MAX_RETRIES=0,
        ANALYSIS_MAX_FILES=max_files,
    )


def make_snapshot() -> RepositoryCodeSnapshot:
    source = "def alpha():\n    return 1\n"
    file = RepositorySourceFile(
        repository_id=REPOSITORY_ID,
        github_repo_id=GITHUB_REPO_ID,
        repository_name="demo",
        commit_sha=COMMIT_SHA,
        file_path="pkg/a.py",
        file_name="a.py",
        file_extension=".py",
        detected_language="Python",
        file_size=len(source.encode("utf-8")),
        source_content=source,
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
        worker_id="settings-test-worker",
        settings=settings,
        clock=lambda: CLOCK + timedelta(seconds=1),
        session_factory=forbidden_session_factory,
    )


def forbidden_session_factory() -> Any:
    raise AssertionError("no DB session may be opened during analysis execution")


def install_offline_boundaries(
    monkeypatch: pytest.MonkeyPatch, snapshot: RepositoryCodeSnapshot
) -> list[RepositoryAnalysisResult]:
    """Replace only DB/prerequisite boundaries; leave engine resolution real."""

    persisted: list[RepositoryAnalysisResult] = []

    monkeypatch.setattr(
        handler_module,
        "validate_analysis_run_ownership",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        handler_module,
        "load_analysis_run_snapshot",
        lambda **_kwargs: snapshot,
    )
    monkeypatch.setattr(
        handler_module,
        "persist_analysis_run_result",
        lambda **kwargs: persisted.append(kwargs["result"]),
    )
    monkeypatch.setattr(
        static_analysis_service.StaticAnalysisService,
        "run",
        lambda _self, _input_data: StaticAnalysisResult(True, True, [], []),
    )
    return persisted


class TransportRecorder:
    """Build real GroqHttpTransport instances backed by httpx.MockTransport."""

    def __init__(self, handler: Any) -> None:
        self.handler = handler
        self.transports: list[GroqHttpTransport] = []
        self.clients: list[httpx.Client] = []

    def __call__(self, config: Any) -> GroqHttpTransport:
        def client_factory() -> httpx.Client:
            client = httpx.Client(
                transport=httpx.MockTransport(self.handler),
                follow_redirects=False,
                trust_env=False,
            )
            self.clients.append(client)
            return client

        transport = GroqHttpTransport(config, client_factory, sleep=lambda _: None)
        self.transports.append(transport)
        return transport


def make_groq_response() -> httpx.Response:
    content = json.dumps(
        {
            "findings": [
                {
                    "source": "ai",
                    "rule_id": "AI001",
                    "title": "Offline Groq finding",
                    "description": "A deterministic fixture finding.",
                    "file_path": "pkg/a.py",
                    "line_number": 1,
                    "severity": "medium",
                    "category": "security",
                    "confidence": "medium",
                    "evidence_excerpt_redacted": "return 1",
                }
            ]
        }
    )
    body = {
        "id": "chatcmpl-offline-worker-settings",
        "object": "chat.completion",
        "created": 1730241104,
        "model": "openai/gpt-oss-20b",
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": content,
                    "refusal": None,
                },
                "finish_reason": "stop",
            }
        ],
    }
    return httpx.Response(
        200,
        json=body,
        request=httpx.Request("POST", GROQ_CHAT_COMPLETIONS_URL),
    )


def test_worker_groq_settings_select_groq_provider_without_mutating_global_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    global_settings = core_config.settings
    before = (
        global_settings.ANALYSIS_PROVIDER,
        global_settings.ANALYSIS_GROQ_MODEL,
        global_settings.ANALYSIS_MAX_FILES,
    )
    custom = make_settings(groq=True, max_files=17)
    snapshot = make_snapshot()
    persisted = install_offline_boundaries(monkeypatch, snapshot)
    recorder = TransportRecorder(lambda _request: make_groq_response())
    constructions: list[dict[str, Any]] = []
    real_service = handler_module.CodeAnalysisService

    def tracking_service(**kwargs: Any) -> CodeAnalysisService:
        constructions.append(kwargs)
        return real_service(
            config=kwargs.get("config"),
            understanding_service=kwargs.get("understanding_service"),
            persistence=kwargs.get("persistence"),
            provider_factory=lambda ai: build_ai_provider(
                ai, transport_factory=recorder
            ),
        )

    monkeypatch.setattr(handler_module, "CodeAnalysisService", tracking_service)

    result = handler_module.AnalysisRunHandler().run(make_context(custom))

    assert len(constructions) == 1
    expected_config = analysis_config_from_settings(custom)
    assert constructions[0]["config"] == expected_config
    assert constructions[0]["config"].ai.provider_name == "groq"
    assert constructions[0]["config"].limits.max_files == 17
    assert constructions[0]["persistence"] is None
    assert result == JobExecutionResult(outcome=JobOutcome.SUCCEEDED)
    assert len(recorder.transports) == 1
    assert recorder.transports[0].is_closed
    assert all(client.is_closed for client in recorder.clients)
    assert len(persisted) == 1
    analysis_result = persisted[0]
    assert isinstance(analysis_result, RepositoryAnalysisResult)
    assert analysis_result.outcome == "complete"
    assert analysis_result.summary.provider_name == "groq"
    assert any(finding.source == "ai" for finding in analysis_result.findings)
    assert core_config.settings is global_settings
    assert (
        global_settings.ANALYSIS_PROVIDER,
        global_settings.ANALYSIS_GROQ_MODEL,
        global_settings.ANALYSIS_MAX_FILES,
    ) == before


def test_worker_noop_settings_select_noop_provider_without_transport_or_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    global_settings = core_config.settings
    before = (
        global_settings.ANALYSIS_PROVIDER,
        global_settings.ANALYSIS_GROQ_MODEL,
        global_settings.ANALYSIS_MAX_FILES,
    )
    custom = make_settings(groq=False, max_files=19)
    object.__setattr__(custom, "ANALYSIS_GROQ_API_KEY", SecretStr(""))
    snapshot = make_snapshot()
    persisted = install_offline_boundaries(monkeypatch, snapshot)
    constructions: list[dict[str, Any]] = []
    real_service = handler_module.CodeAnalysisService

    def forbidden_transport(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("noop must never create a Groq transport")

    def forbidden_client(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("noop must never create an HTTP client")

    def forbidden_context(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("noop must never build prompt context")

    def tracking_service(**kwargs: Any) -> CodeAnalysisService:
        constructions.append(kwargs)
        return real_service(
            config=kwargs.get("config"),
            understanding_service=kwargs.get("understanding_service"),
            persistence=kwargs.get("persistence"),
        )

    monkeypatch.setattr(handler_module, "CodeAnalysisService", tracking_service)
    monkeypatch.setattr(GroqHttpTransport, "__init__", forbidden_transport)
    monkeypatch.setattr(httpx, "Client", forbidden_client)
    monkeypatch.setattr(
        code_analysis_service, "build_minimal_context", forbidden_context
    )

    result = handler_module.AnalysisRunHandler().run(make_context(custom))

    assert len(constructions) == 1
    assert constructions[0]["config"] == analysis_config_from_settings(custom)
    assert constructions[0]["config"].limits.max_files == 19
    assert constructions[0]["config"].ai.groq_api_key is None
    assert result == JobExecutionResult(outcome=JobOutcome.SUCCEEDED)
    assert len(persisted) == 1
    analysis_result = persisted[0]
    assert isinstance(analysis_result, RepositoryAnalysisResult)
    assert analysis_result.outcome == "complete"
    assert analysis_result.summary.provider_name == "noop"
    assert analysis_result.findings == []
    assert core_config.settings is global_settings
    assert (
        global_settings.ANALYSIS_PROVIDER,
        global_settings.ANALYSIS_GROQ_MODEL,
        global_settings.ANALYSIS_MAX_FILES,
    ) == before


def test_engine_keeps_default_constructor_kwargs_and_forwards_config_only_when_supplied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshot = make_snapshot()
    monkeypatch.setattr(
        static_analysis_service.StaticAnalysisService,
        "run",
        lambda _self, _input_data: StaticAnalysisResult(True, True, [], []),
    )
    constructions: list[dict[str, Any]] = []
    real_service = handler_module.CodeAnalysisService

    def tracking_service(**kwargs: Any) -> CodeAnalysisService:
        constructions.append(kwargs)
        return real_service(
            config=kwargs.get("config"),
            understanding_service=kwargs.get("understanding_service"),
            persistence=kwargs.get("persistence"),
        )

    monkeypatch.setattr(handler_module, "CodeAnalysisService", tracking_service)

    handler_module.execute_analysis_run_engine(snapshot=snapshot)
    handler_module.execute_analysis_run_engine(
        snapshot=snapshot,
        config=analysis_config_from_settings(make_settings(groq=True)),
    )

    assert len(constructions) == 2
    assert set(constructions[0]) == {"understanding_service", "persistence"}
    assert set(constructions[1]) == {
        "config",
        "understanding_service",
        "persistence",
    }
    assert constructions[1]["config"].ai.provider_name == "groq"


def test_analysis_execution_remains_db_session_free_with_custom_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    custom = make_settings(groq=True, max_files=31)
    snapshot = make_snapshot()
    persisted = install_offline_boundaries(monkeypatch, snapshot)
    recorder = TransportRecorder(lambda _request: make_groq_response())
    service_instances: list[CodeAnalysisService] = []
    real_service = handler_module.CodeAnalysisService

    def tracking_service(**kwargs: Any) -> CodeAnalysisService:
        instance = real_service(
            config=kwargs.get("config"),
            understanding_service=kwargs.get("understanding_service"),
            persistence=kwargs.get("persistence"),
            provider_factory=lambda ai: build_ai_provider(
                ai, transport_factory=recorder
            ),
        )
        service_instances.append(instance)
        return instance

    monkeypatch.setattr(handler_module, "CodeAnalysisService", tracking_service)

    outcome = handler_module.AnalysisRunHandler().run(make_context(custom))

    assert outcome == JobExecutionResult(outcome=JobOutcome.SUCCEEDED)
    assert len(service_instances) == 1
    assert service_instances[0].persistence is None
    assert isinstance(service_instances[0].provider, GroqProvider)
    assert len(recorder.clients) == 1
    assert recorder.clients[0].is_closed
    assert len(persisted) == 1
    assert persisted[0].outcome == "complete"


def test_bootstrap_creates_no_http_client_or_provider() -> None:
    def forbidden_transport(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("bootstrap must not create a Groq transport")

    def forbidden_client(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("bootstrap must not create an HTTP client")

    def forbidden_service(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("bootstrap must not create a CodeAnalysisService")

    with (
        patch.object(GroqHttpTransport, "__init__", forbidden_transport),
        patch.object(httpx, "Client", forbidden_client),
        patch.object(CodeAnalysisService, "__init__", forbidden_service),
    ):
        registry = build_worker_registry()

    assert registry.get_handler("analysis_run") is not None
