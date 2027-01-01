"""Focused tests for the synchronous Groq HTTP transport."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.core.analysis_config import (
    DEFAULT_GROQ_MODEL,
    GROQ_API_BASE_URL,
    AIProviderConfig,
)
from app.services.ai_provider import AIProviderError
from app.services.groq_http_transport import (
    GROQ_CHAT_COMPLETIONS_URL,
    GroqHttpTransport,
)

FAKE_API_KEY = "gsk_fakeTransportCredentialDoNotUse987654321"


@pytest.fixture(autouse=True)
def forbid_real_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("real network requests are forbidden in transport tests")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)


def make_config(**overrides: Any) -> AIProviderConfig:
    params: dict[str, Any] = {
        "provider_name": "groq",
        "groq_api_key": SecretStr(FAKE_API_KEY),
        "groq_model": DEFAULT_GROQ_MODEL,
        "timeout_seconds": 7,
    }
    params.update(overrides)
    return AIProviderConfig(**params)


def make_factory(
    handler: Callable[[httpx.Request], httpx.Response],
    clients: list[httpx.Client] | None = None,
) -> Callable[[], httpx.Client]:
    def factory() -> httpx.Client:
        client = httpx.Client(
            transport=httpx.MockTransport(handler),
            follow_redirects=False,
            trust_env=False,
        )
        if clients is not None:
            clients.append(client)
        return client

    return factory


def test_fixed_groq_chat_completions_endpoint() -> None:
    assert GROQ_API_BASE_URL == "https://api.groq.com/openai/v1"
    assert (
        GROQ_CHAT_COMPLETIONS_URL == "https://api.groq.com/openai/v1/chat/completions"
    )

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"id": "fake-response"})

    with GroqHttpTransport(make_config(), make_factory(handler)) as transport:
        response = transport.post_chat_completion({"model": DEFAULT_GROQ_MODEL})

    assert len(requests) == 1
    assert str(requests[0].url) == GROQ_CHAT_COMPLETIONS_URL
    assert requests[0].method == "POST"
    assert response.status_code == 200


def test_bearer_authorization_and_configured_timeout() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True})

    with GroqHttpTransport(
        make_config(timeout_seconds=11), make_factory(handler)
    ) as transport:
        transport.post_chat_completion({"model": DEFAULT_GROQ_MODEL})

    request = requests[0]
    assert request.headers["Authorization"] == f"Bearer {FAKE_API_KEY}"
    assert request.headers["Accept"] == "application/json"
    assert request.headers["Content-Type"] == "application/json"
    assert request.extensions["timeout"] == {
        "connect": 11.0,
        "read": 11.0,
        "write": 11.0,
        "pool": 11.0,
    }


def test_json_payload_forwarded_without_mutation() -> None:
    payload: dict[str, Any] = {
        "model": DEFAULT_GROQ_MODEL,
        "messages": [{"role": "user", "content": "Review this snippet."}],
        "temperature": 0,
        "response_format": {"type": "json_object"},
    }
    original = json.dumps(payload, sort_keys=True)
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, text="{}")

    with GroqHttpTransport(make_config(), make_factory(handler)) as transport:
        transport.post_chat_completion(payload)

    assert bodies == [payload]
    assert json.dumps(payload, sort_keys=True) == original


def test_raw_response_returned_without_parsing_or_status_interpretation() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            503,
            text="upstream raw body",
            headers={"x-groq-diagnostic": "test"},
        )

    with GroqHttpTransport(make_config(), make_factory(handler)) as transport:
        response = transport.post_chat_completion({"model": DEFAULT_GROQ_MODEL})

    assert isinstance(response, httpx.Response)
    assert response.status_code == 503
    assert response.headers["x-groq-diagnostic"] == "test"
    # Response content remains readable after deterministic client closure.
    assert response.text == "upstream raw body"


def test_no_retry_loop_on_upstream_failure() -> None:
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(500, text="error")

    with GroqHttpTransport(make_config(), make_factory(handler)) as transport:
        response = transport.post_chat_completion({"model": DEFAULT_GROQ_MODEL})

    assert calls == 1
    assert response.status_code == 500


def test_invalid_credentials_rejected_before_client_creation_or_request() -> None:
    clients: list[httpx.Client] = []
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text="{}")

    factory = make_factory(handler, clients)

    def bypass_key_validation(key: Any) -> AIProviderConfig:
        """Simulate invalid runtime config that passed M1.13.1 validation."""

        config = make_config()
        object.__setattr__(config, "groq_api_key", key)
        return config

    invalid_value_configs = [
        AIProviderConfig(provider_name="noop", groq_api_key=SecretStr(FAKE_API_KEY)),
        bypass_key_validation(SecretStr("")),
        bypass_key_validation(SecretStr("  \t ")),
        bypass_key_validation(SecretStr("bad\nkey")),
    ]

    for config in invalid_value_configs:
        with pytest.raises(ValueError, match="Groq transport"):
            GroqHttpTransport(config, factory)

    for bad_key in (None, FAKE_API_KEY):
        with pytest.raises(TypeError, match="SecretStr API key"):
            GroqHttpTransport(bypass_key_validation(bad_key), factory)

    with pytest.raises(TypeError, match="AIProviderConfig"):
        GroqHttpTransport("invalid", factory)  # type: ignore[arg-type]

    assert clients == []
    assert requests == []


def test_invalid_timeout_rejected_before_request() -> None:
    config = make_config()
    object.__setattr__(config, "timeout_seconds", 0)
    with pytest.raises(ValueError, match="positive timeout"):
        GroqHttpTransport(config, make_factory(lambda _: httpx.Response(200)))


def test_client_closure_and_context_manager_lifecycle() -> None:
    clients: list[httpx.Client] = []
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text="{}")

    transport = GroqHttpTransport(make_config(), make_factory(handler, clients))
    assert transport.is_closed is False
    assert clients[0].is_closed is False

    transport.post_chat_completion({"model": DEFAULT_GROQ_MODEL})
    transport.close()
    transport.close()  # idempotent

    assert transport.is_closed is True
    assert clients[0].is_closed is True
    with pytest.raises(RuntimeError, match="closed"):
        transport.post_chat_completion({"model": DEFAULT_GROQ_MODEL})
    with pytest.raises(RuntimeError, match="closed"), transport:
        pass

    calls_before = len(requests)
    with GroqHttpTransport(make_config(), make_factory(handler, clients)) as managed:
        assert managed.is_closed is False
        managed.post_chat_completion({"model": DEFAULT_GROQ_MODEL})
    assert managed.is_closed is True
    assert clients[1].is_closed is True
    assert len(requests) == calls_before + 1


def test_invalid_payload_rejected_before_sending() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text="{}")

    with GroqHttpTransport(make_config(), make_factory(handler)) as transport:
        with pytest.raises(TypeError, match="JSON object"):
            transport.post_chat_completion(["not", "an", "object"])  # type: ignore[arg-type]
        for bad_payload in (
            {"model": object()},
            {"temperature": float("nan")},
        ):
            with pytest.raises(ValueError, match="JSON-compatible"):
                transport.post_chat_completion(bad_payload)

    assert requests == []


def test_api_key_never_exposed_in_representations_or_error_messages() -> None:
    def connection_error(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    def capture(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="{}")

    transport = GroqHttpTransport(make_config(), make_factory(capture))
    for rendered in (repr(transport), str(transport), repr(make_config())):
        assert FAKE_API_KEY not in rendered
    assert "<redacted>" in repr(make_config())
    transport.close()

    with (
        GroqHttpTransport(make_config(), make_factory(connection_error)) as failing,
        pytest.raises(AIProviderError) as exc_info,
    ):
        failing.post_chat_completion({"model": DEFAULT_GROQ_MODEL})

    assert FAKE_API_KEY not in str(exc_info.value)
    assert exc_info.value.__cause__ is None

    with (
        GroqHttpTransport(make_config(), make_factory(capture)) as transport,
        pytest.raises(ValueError, match="JSON-compatible") as payload_exc,
    ):
        transport.post_chat_completion({"key": FAKE_API_KEY, "bad": object()})

    assert FAKE_API_KEY not in str(payload_exc.value)
    assert payload_exc.value.__cause__ is None
