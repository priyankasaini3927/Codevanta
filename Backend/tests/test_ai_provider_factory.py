"""Focused tests for AI provider factory selection and transport isolation."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.core.analysis_config import (
    DEFAULT_GROQ_MODEL,
    AIProviderConfig,
    AnalysisLimits,
)
from app.schemas.analysis import PromptContext, ProviderFindingsEnvelope
from app.schemas.repository_code import RepositoryCodeSnapshot, RepositorySourceFile
from app.services.ai_provider import (
    AIProvider,
    AIProviderError,
    NoopProvider,
    build_minimal_context,
)
from app.services.ai_provider_factory import build_ai_provider
from app.services.analysis_input_service import bind_analysis_input
from app.services.code_understanding_service import CodeUnderstandingService
from app.services.groq_http_transport import (
    GROQ_CHAT_COMPLETIONS_URL,
    GroqHttpTransport,
)
from app.services.groq_provider import GroqProvider

FAKE_API_KEY = "gsk_fakeFactoryCredentialDoNotUse987654321"
REPOSITORY_ID = "11111111-1111-1111-1111-111111111111"
COMMIT_SHA = "a" * 40
GITHUB_REPO_ID = 424242


@pytest.fixture(autouse=True)
def forbid_real_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("real network requests are forbidden in factory tests")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)


def make_context() -> PromptContext:
    source = "def alpha():\n    return 1\n"
    file = RepositorySourceFile(
        repository_id=REPOSITORY_ID,
        github_repo_id=GITHUB_REPO_ID,
        repository_name="codevanta-test",
        commit_sha=COMMIT_SHA,
        file_path="pkg/a.py",
        file_name="a.py",
        file_extension=".py",
        detected_language="Python",
        file_size=len(source.encode("utf-8")),
        source_content=source,
        directory_hierarchy=["pkg"],
    )
    snapshot = RepositoryCodeSnapshot(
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
    understanding = CodeUnderstandingService().understand_repository_code(snapshot)
    input_data = bind_analysis_input(snapshot, understanding, AnalysisLimits())
    return build_minimal_context(input_data, [])


def make_success_response() -> httpx.Response:
    content = json.dumps({"findings": []})
    body = {
        "id": "chatcmpl-fake-factory-response",
        "object": "chat.completion",
        "created": 1730241104,
        "model": DEFAULT_GROQ_MODEL,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content, "refusal": None},
                "finish_reason": "stop",
            }
        ],
    }
    return httpx.Response(
        200,
        json=body,
        request=httpx.Request("POST", GROQ_CHAT_COMPLETIONS_URL),
    )


class TransportRecorder:
    """Build real GroqHttpTransport instances with deterministic offline I/O."""

    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        self.handler = handler
        self.configs: list[AIProviderConfig] = []
        self.transports: list[GroqHttpTransport] = []
        self.clients: list[httpx.Client] = []

    def __call__(self, config: AIProviderConfig) -> GroqHttpTransport:
        self.configs.append(config)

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

    def assert_all_closed(self) -> None:
        assert self.transports
        assert all(transport.is_closed for transport in self.transports)
        assert all(client.is_closed for client in self.clients)


def test_noop_selection_returns_noop_provider_without_http_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = AIProviderConfig(
        provider_name="noop", groq_api_key=SecretStr(FAKE_API_KEY)
    )

    def forbidden_secret(*_args: Any, **_kwargs: Any) -> str:
        raise AssertionError("noop selection must not access the API key")

    monkeypatch.setattr(SecretStr, "get_secret_value", forbidden_secret)

    def forbidden_transport(_: AIProviderConfig) -> GroqHttpTransport:
        raise AssertionError("noop selection must not create a transport")

    provider = build_ai_provider(config, transport_factory=forbidden_transport)

    assert isinstance(provider, NoopProvider)
    assert provider.name == "noop"
    assert provider.requires_context is False
    result = provider.complete_json(None, ProviderFindingsEnvelope, config)
    assert result.provider_name == "noop"
    assert result.candidates == []
    assert result.prompt_count == 0


def test_groq_selection_passes_exact_config_and_injected_transport_factory() -> None:
    config = AIProviderConfig(
        provider_name="groq",
        groq_api_key=SecretStr(FAKE_API_KEY),
        groq_model="openai/gpt-oss-20b",
        timeout_seconds=11,
        max_retries=3,
    )
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return make_success_response()

    recorder = TransportRecorder(handler)
    provider = build_ai_provider(config, transport_factory=recorder)

    assert isinstance(provider, GroqProvider)
    assert provider.name == "groq"
    assert provider.requires_context is True
    assert provider.model == "openai/gpt-oss-20b"

    result = provider.complete_json(make_context(), ProviderFindingsEnvelope, config)

    assert recorder.configs == [config]
    assert len(requests) == 1
    assert str(requests[0].url) == GROQ_CHAT_COMPLETIONS_URL
    assert json.loads(requests[0].content)["model"] == "openai/gpt-oss-20b"
    assert result.provider_name == "groq"
    assert result.provider_model == "openai/gpt-oss-20b"
    assert result.candidates == []
    recorder.assert_all_closed()


def test_groq_selection_does_not_create_client_until_complete_json() -> None:
    config = AIProviderConfig(
        provider_name="groq", groq_api_key=SecretStr(FAKE_API_KEY)
    )
    recorder = TransportRecorder(lambda _: make_success_response())

    provider = build_ai_provider(config, transport_factory=recorder)

    assert isinstance(provider, AIProvider)
    assert recorder.configs == []
    assert recorder.transports == []
    assert recorder.clients == []


def test_unsupported_provider_rejected_defensively() -> None:
    config = AIProviderConfig()
    object.__setattr__(config, "provider_name", "unsupported")

    def forbidden_transport(_: AIProviderConfig) -> GroqHttpTransport:
        raise AssertionError("unsupported provider must not create a transport")

    with pytest.raises(ValueError, match="unsupported AI provider"):
        build_ai_provider(config, transport_factory=forbidden_transport)


def test_invalid_config_type_rejected() -> None:
    with pytest.raises(TypeError, match="config must be AIProviderConfig"):
        build_ai_provider(None)  # type: ignore[arg-type]


def test_groq_default_transport_factory_is_lazy_on_invalid_context() -> None:
    config = AIProviderConfig(
        provider_name="groq", groq_api_key=SecretStr(FAKE_API_KEY)
    )
    provider = build_ai_provider(config)

    assert isinstance(provider, GroqProvider)
    with pytest.raises(AIProviderError):
        provider.complete_json(None, ProviderFindingsEnvelope, config)
