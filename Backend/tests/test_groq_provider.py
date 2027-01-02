"""Focused tests for the Groq AIProvider adapter and its transport lifecycle."""

from __future__ import annotations

import inspect
import json
import logging
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from pydantic import BaseModel, SecretStr

from app.core.analysis_config import (
    DEFAULT_GROQ_MODEL,
    AIProviderConfig,
    AnalysisLimits,
)
from app.schemas.analysis import (
    PromptContext,
    ProviderFindingsEnvelope,
    ProviderResult,
)
from app.schemas.repository_code import RepositoryCodeSnapshot, RepositorySourceFile
from app.services.ai_provider import AIProvider, AIProviderError, build_minimal_context
from app.services.analysis_input_service import bind_analysis_input
from app.services.code_understanding_service import CodeUnderstandingService
from app.services.groq_http_transport import (
    GROQ_CHAT_COMPLETIONS_URL,
    GroqHttpTransport,
)
from app.services.groq_prompt_contract import build_groq_prompt_contract
from app.services.groq_provider import GroqProvider

FAKE_API_KEY = "gsk_fakeProviderCredentialDoNotUse987654321"
SENSITIVE_MARKER = "SENSITIVE_PROVIDER_MARKER_DO_NOT_LOG"
REPOSITORY_ID = "11111111-1111-1111-1111-111111111111"
COMMIT_SHA = "a" * 40
GITHUB_REPO_ID = 424242


@pytest.fixture(autouse=True)
def forbid_real_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("real network requests are forbidden in provider tests")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)


@pytest.fixture(autouse=True)
def forbid_real_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(_: float) -> None:
        raise AssertionError("real sleeping is forbidden in provider tests")

    monkeypatch.setattr(
        "app.services.groq_http_transport.time", SimpleNamespace(sleep=forbidden)
    )


def make_config(**overrides: Any) -> AIProviderConfig:
    params: dict[str, Any] = {
        "provider_name": "groq",
        "groq_api_key": SecretStr(FAKE_API_KEY),
        "groq_model": DEFAULT_GROQ_MODEL,
        "timeout_seconds": 7,
        "max_retries": 0,
    }
    params.update(overrides)
    return AIProviderConfig(**params)


def make_context(source: str = "def alpha():\n    return 1\n") -> PromptContext:
    normalized = source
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


def make_finding(**overrides: Any) -> dict[str, Any]:
    finding: dict[str, Any] = {
        "source": "ai",
        "rule_id": "AI001",
        "title": "Fake provider finding",
        "description": "A safe fabricated description.",
        "file_path": "pkg/a.py",
        "line_number": 1,
        "severity": "medium",
        "category": "security",
        "confidence": "medium",
        "evidence_excerpt_redacted": "return 1",
    }
    finding.update(overrides)
    return finding


def content_json(findings: list[dict[str, Any]]) -> str:
    return json.dumps({"findings": findings})


def make_chat_completion(content: str, **choice_overrides: Any) -> dict[str, Any]:
    choice: dict[str, Any] = {
        "index": 0,
        "message": {
            "role": "assistant",
            "content": content,
            "refusal": None,
        },
        "finish_reason": "stop",
    }
    choice.update(choice_overrides)
    return {
        "id": "chatcmpl-fake-provider-response",
        "object": "chat.completion",
        "created": 1730241104,
        "model": DEFAULT_GROQ_MODEL,
        "choices": [choice],
    }


def make_success_response(
    findings: list[dict[str, Any]] | None = None,
) -> httpx.Response:
    body = make_chat_completion(
        json.dumps({"findings": findings if findings is not None else [make_finding()]})
    )
    return httpx.Response(
        200, json=body, request=httpx.Request("POST", GROQ_CHAT_COMPLETIONS_URL)
    )


class TransportRecorder:
    """Build real GroqHttpTransport instances with deterministic offline I/O."""

    def __init__(
        self,
        handler: Callable[[httpx.Request], httpx.Response],
        *,
        sleeps: list[float] | None = None,
    ) -> None:
        self.handler = handler
        self.sleeps: list[float] = sleeps if sleeps is not None else []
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

        transport = GroqHttpTransport(config, client_factory, sleep=self.sleeps.append)
        self.transports.append(transport)
        return transport

    def assert_all_closed(self) -> None:
        assert self.transports
        assert all(transport.is_closed for transport in self.transports)
        assert all(client.is_closed for client in self.clients)


def test_provider_conforms_to_ai_provider_interface() -> None:
    config = make_config(groq_model="openai/gpt-oss-20b")
    provider = GroqProvider(config)

    assert isinstance(provider, AIProvider)
    assert provider.name == "groq"
    assert provider.requires_context is True
    assert provider.model == "openai/gpt-oss-20b"
    assert inspect.signature(GroqProvider.complete_json) == inspect.signature(
        AIProvider.complete_json
    )


@pytest.mark.parametrize("bad", ["not-config", None, {}])
def test_constructor_rejects_invalid_config(bad: Any) -> None:
    with pytest.raises(TypeError, match="config must be AIProviderConfig"):
        GroqProvider(bad)


def test_constructor_rejects_non_groq_config() -> None:
    config = make_config(provider_name="noop", groq_api_key=None)

    with pytest.raises(ValueError, match="requires the groq provider"):
        GroqProvider(config)


def test_valid_request_construction_and_successful_parsing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    context = make_context()
    config = make_config(groq_model="openai/gpt-oss-20b")
    expected_finding = make_finding()
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return make_success_response([expected_finding])

    recorder = TransportRecorder(handler)
    provider = GroqProvider(config, transport_factory=recorder)

    with caplog.at_level(logging.DEBUG):
        result = provider.complete_json(context, ProviderFindingsEnvelope, config)

    expected_contract = build_groq_prompt_contract(
        context, response_model=ProviderFindingsEnvelope
    )
    assert len(requests) == 1
    request = requests[0]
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
    assert payload["model"] == "openai/gpt-oss-20b"
    assert payload["messages"] == expected_contract["messages"]
    assert payload["response_format"] == expected_contract["response_format"]
    assert payload["temperature"] == 0
    assert payload["n"] == 1
    assert f"Bearer {FAKE_API_KEY}" not in caplog.text
    assert FAKE_API_KEY not in caplog.text

    assert isinstance(result, ProviderResult)
    assert result.provider_name == "groq"
    assert result.provider_model == "openai/gpt-oss-20b"
    assert result.unavailable is False
    assert len(result.candidates) == 1
    assert result.candidates[0].source == "ai"
    assert result.candidates[0].rule_id == expected_finding["rule_id"]
    assert result.candidates[0].file_path == "pkg/a.py"

    assert recorder.configs == [config]
    assert len(recorder.transports) == 1
    recorder.assert_all_closed()


@pytest.mark.parametrize("bad_context", [None, "not-context", {}, object()])
def test_invalid_context_rejected_without_transport(
    bad_context: Any, caplog: pytest.LogCaptureFixture
) -> None:
    config = make_config()
    recorder = TransportRecorder(lambda _: make_success_response())
    provider = GroqProvider(config, transport_factory=recorder)

    with (
        caplog.at_level(logging.DEBUG),
        pytest.raises(AIProviderError) as exc_info,
    ):
        provider.complete_json(bad_context, ProviderFindingsEnvelope, config)

    assert exc_info.value.__cause__ is None
    assert exc_info.value.__suppress_context__ is True
    assert "invalid_context" in caplog.text
    assert FAKE_API_KEY not in str(exc_info.value)
    assert FAKE_API_KEY not in caplog.text
    assert recorder.configs == []
    assert recorder.transports == []
    assert recorder.clients == []


@pytest.mark.parametrize(
    "bad_model",
    [None, BaseModel, object, str, "ProviderFindingsEnvelope", ProviderResult],
)
def test_invalid_response_model_rejected_without_transport(
    bad_model: Any, caplog: pytest.LogCaptureFixture
) -> None:
    config = make_config()
    recorder = TransportRecorder(lambda _: make_success_response())
    provider = GroqProvider(config, transport_factory=recorder)

    with (
        caplog.at_level(logging.DEBUG),
        pytest.raises(AIProviderError) as exc_info,
    ):
        provider.complete_json(
            make_context(),
            bad_model,
            config,  # type: ignore[arg-type]
        )

    assert exc_info.value.__cause__ is None
    assert exc_info.value.__suppress_context__ is True
    assert "invalid_response_model" in caplog.text
    assert FAKE_API_KEY not in str(exc_info.value)
    assert recorder.transports == []
    assert recorder.clients == []


def test_invalid_limits_rejected_without_transport() -> None:
    config = make_config()
    recorder = TransportRecorder(lambda _: make_success_response())
    provider = GroqProvider(config, transport_factory=recorder)

    with pytest.raises(TypeError, match="limits must be AIProviderConfig"):
        provider.complete_json(
            make_context(),
            ProviderFindingsEnvelope,
            None,  # type: ignore[arg-type]
        )

    assert recorder.transports == []
    assert recorder.clients == []


@pytest.mark.parametrize("status", [400, 401, 429, 500, 502, 503])
def test_non_2xx_response_rejected_and_transport_closed(
    status: int, caplog: pytest.LogCaptureFixture
) -> None:
    config = make_config()
    response = httpx.Response(
        status,
        text=f"upstream failure {SENSITIVE_MARKER}",
        request=httpx.Request("POST", GROQ_CHAT_COMPLETIONS_URL),
    )
    recorder = TransportRecorder(lambda _: response)
    provider = GroqProvider(config, transport_factory=recorder)

    with (
        caplog.at_level(logging.DEBUG),
        pytest.raises(AIProviderError) as exc_info,
    ):
        provider.complete_json(make_context(), ProviderFindingsEnvelope, config)

    assert exc_info.value.__cause__ is None
    assert "unsuccessful_response" in caplog.text
    assert SENSITIVE_MARKER not in str(exc_info.value)
    assert SENSITIVE_MARKER not in caplog.text
    assert FAKE_API_KEY not in caplog.text
    assert recorder.sleeps == []
    recorder.assert_all_closed()


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="{not json " + SENSITIVE_MARKER),
        httpx.Response(
            200, json=make_chat_completion(content_json([]), finish_reason="length")
        ),
        httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": content_json([]),
                            "refusal": "denied " + SENSITIVE_MARKER,
                        },
                        "finish_reason": "stop",
                    }
                ]
            },
        ),
        httpx.Response(
            200,
            json={
                "choices": [make_chat_completion(content_json([]))["choices"][0]] * 2
            },
        ),
        httpx.Response(
            200,
            json=make_chat_completion(
                json.dumps({"findings": [make_finding(severity="unknown")]})
            ),
        ),
    ],
)
def test_malformed_response_rejected_safely_and_transport_closed(
    response: httpx.Response, caplog: pytest.LogCaptureFixture
) -> None:
    response.request = httpx.Request("POST", GROQ_CHAT_COMPLETIONS_URL)
    config = make_config()
    recorder = TransportRecorder(lambda _: response)
    provider = GroqProvider(config, transport_factory=recorder)

    with (
        caplog.at_level(logging.DEBUG),
        pytest.raises(AIProviderError) as exc_info,
    ):
        provider.complete_json(make_context(), ProviderFindingsEnvelope, config)

    assert exc_info.value.__cause__ is None
    assert exc_info.value.__suppress_context__ is True
    assert SENSITIVE_MARKER not in str(exc_info.value)
    assert SENSITIVE_MARKER not in caplog.text
    assert FAKE_API_KEY not in caplog.text
    assert "Groq structured response rejected:" in caplog.text
    recorder.assert_all_closed()


def test_transport_exception_is_sanitized_and_transport_closed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"connection failure mentioning {SENSITIVE_MARKER}")

    config = make_config()
    recorder = TransportRecorder(handler)
    provider = GroqProvider(config, transport_factory=recorder)

    with (
        caplog.at_level(logging.DEBUG),
        pytest.raises(AIProviderError) as exc_info,
    ):
        provider.complete_json(make_context(), ProviderFindingsEnvelope, config)

    assert exc_info.value.__cause__ is None
    assert exc_info.value.__suppress_context__ is True
    assert SENSITIVE_MARKER not in str(exc_info.value)
    assert SENSITIVE_MARKER not in caplog.text
    assert FAKE_API_KEY not in caplog.text
    assert "Groq transport request failed: ConnectError" in caplog.text
    recorder.assert_all_closed()


def test_existing_retry_behavior_and_per_call_transport_ownership() -> None:
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                429,
                request=httpx.Request("POST", GROQ_CHAT_COMPLETIONS_URL),
            )
        return make_success_response()

    config = make_config(max_retries=2)
    recorder = TransportRecorder(handler)
    provider = GroqProvider(config, transport_factory=recorder)

    result = provider.complete_json(make_context(), ProviderFindingsEnvelope, config)

    assert calls == 2
    assert recorder.sleeps == [0.5]
    assert len(recorder.transports) == 1
    assert recorder.configs == [config]
    assert len(result.candidates) == 1
    recorder.assert_all_closed()
