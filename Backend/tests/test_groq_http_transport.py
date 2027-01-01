"""Focused tests for the synchronous Groq HTTP transport."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.core.analysis_config import (
    DEFAULT_GROQ_MODEL,
    GROQ_API_BASE_URL,
    AIProviderConfig,
)
from app.core.config import MAX_ANALYSIS_PROVIDER_RETRIES
from app.services.ai_provider import AIProviderError
from app.services.groq_http_transport import (
    GROQ_CHAT_COMPLETIONS_URL,
    GroqHttpTransport,
)
from app.services.groq_response_parser import parse_groq_findings_response

FAKE_API_KEY = "gsk_fakeTransportCredentialDoNotUse987654321"
SENSITIVE_MARKER = "SENSITIVE_TRANSPORT_MARKER_DO_NOT_LOG"


@pytest.fixture(autouse=True)
def forbid_real_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("real network requests are forbidden in transport tests")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)


@pytest.fixture(autouse=True)
def forbid_real_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(_: float) -> None:
        raise AssertionError("real sleeping is forbidden in transport tests")

    monkeypatch.setattr(
        "app.services.groq_http_transport.time", SimpleNamespace(sleep=forbidden)
    )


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


def make_transport(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    config: AIProviderConfig | None = None,
    sleeps: list[float] | None = None,
    clients: list[httpx.Client] | None = None,
) -> GroqHttpTransport:
    recorded = sleeps if sleeps is not None else []
    return GroqHttpTransport(
        config or make_config(),
        make_factory(handler, clients),
        sleep=recorded.append,
    )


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


@pytest.mark.parametrize("status", [502, 503])
def test_raw_response_returned_without_parsing_or_status_interpretation(
    status: int,
) -> None:
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            status,
            text="upstream raw body",
            headers={"x-groq-diagnostic": "test"},
        )

    sleeps: list[float] = []
    with make_transport(handler, sleeps=sleeps) as transport:
        response = transport.post_chat_completion({"model": DEFAULT_GROQ_MODEL})

    assert calls == 1
    assert sleeps == []
    assert isinstance(response, httpx.Response)
    assert response.status_code == status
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

    sleeps: list[float] = []
    with (
        GroqHttpTransport(
            make_config(), make_factory(connection_error), sleep=sleeps.append
        ) as failing,
        pytest.raises(AIProviderError) as exc_info,
    ):
        failing.post_chat_completion({"model": DEFAULT_GROQ_MODEL})

    assert sleeps == [0.5, 1.0]

    assert FAKE_API_KEY not in str(exc_info.value)
    assert exc_info.value.__cause__ is None

    with (
        GroqHttpTransport(make_config(), make_factory(capture)) as transport,
        pytest.raises(ValueError, match="JSON-compatible") as payload_exc,
    ):
        transport.post_chat_completion({"key": FAKE_API_KEY, "bad": object()})

    assert FAKE_API_KEY not in str(payload_exc.value)
    assert payload_exc.value.__cause__ is None


def test_successful_first_attempt_does_not_retry() -> None:
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"id": "fake-ok"})

    sleeps: list[float] = []
    with make_transport(handler, sleeps=sleeps) as transport:
        response = transport.post_chat_completion({"model": DEFAULT_GROQ_MODEL})

    assert calls == 1
    assert sleeps == []
    assert response.status_code == 200
    assert response.json() == {"id": "fake-ok"}


def test_transient_connection_failure_then_success() -> None:
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectError("connection refused with internal details")
        return httpx.Response(200, text="recovered")

    sleeps: list[float] = []
    with make_transport(handler, sleeps=sleeps) as transport:
        response = transport.post_chat_completion({"model": DEFAULT_GROQ_MODEL})

    assert calls == 2
    assert sleeps == [0.5]
    assert response.status_code == 200
    assert response.text == "recovered"


def test_transient_http_status_then_success() -> None:
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, text="rate limited")
        return httpx.Response(200, text="recovered")

    sleeps: list[float] = []
    with make_transport(
        handler, config=make_config(max_retries=3), sleeps=sleeps
    ) as transport:
        response = transport.post_chat_completion({"model": DEFAULT_GROQ_MODEL})

    assert calls == 2
    assert sleeps == [0.5]
    assert response.status_code == 200


@pytest.mark.parametrize("status", [429])
def test_retryable_status_classification_then_success(status: int) -> None:
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(status, text="transient")
        return httpx.Response(200, text="ok")

    sleeps: list[float] = []
    with make_transport(handler, sleeps=sleeps) as transport:
        response = transport.post_chat_completion({"model": DEFAULT_GROQ_MODEL})

    assert calls == 2
    assert sleeps == [0.5]
    assert response.status_code == 200


@pytest.mark.parametrize(
    "status", [400, 401, 403, 404, 408, 409, 422, 500, 501, 502, 503, 504, 505]
)
def test_non_retryable_status_single_attempt(status: int) -> None:
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status, text="permanent")

    sleeps: list[float] = []
    with make_transport(handler, sleeps=sleeps) as transport:
        response = transport.post_chat_completion({"model": DEFAULT_GROQ_MODEL})

    assert calls == 1
    assert sleeps == []
    assert response.status_code == status
    assert response.text == "permanent"


@pytest.mark.parametrize(
    "error",
    [
        httpx.ReadTimeout,
        httpx.WriteTimeout,
        httpx.ReadError,
        httpx.WriteError,
        httpx.RemoteProtocolError,
        httpx.CloseError,
        httpx.TooManyRedirects,
        httpx.ProxyError,
    ],
)
def test_ambiguous_or_permanent_post_failures_are_not_retried(
    error: type[httpx.HTTPError],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """POST may have executed upstream, so ambiguous failures must not retry."""

    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise error(f"failure mentioning {SENSITIVE_MARKER}")

    sleeps: list[float] = []
    with (
        caplog.at_level(logging.DEBUG),
        make_transport(
            handler, config=make_config(max_retries=2), sleeps=sleeps
        ) as transport,
        pytest.raises(AIProviderError) as exc_info,
    ):
        transport.post_chat_completion({"model": DEFAULT_GROQ_MODEL})

    assert calls == 1
    assert sleeps == []
    assert exc_info.value.__cause__ is None
    assert SENSITIVE_MARKER not in str(exc_info.value)
    assert SENSITIVE_MARKER not in caplog.text
    assert FAKE_API_KEY not in caplog.text


def test_transport_failure_exhaustion_raises_sanitized_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ConnectError(f"connection failure mentioning {SENSITIVE_MARKER}")

    sleeps: list[float] = []
    with (
        caplog.at_level(logging.DEBUG),
        make_transport(
            handler, config=make_config(max_retries=2), sleeps=sleeps
        ) as transport,
        pytest.raises(AIProviderError) as exc_info,
    ):
        transport.post_chat_completion({"model": DEFAULT_GROQ_MODEL})

    assert calls == 3
    assert sleeps == [0.5, 1.0]
    assert exc_info.value.__cause__ is None
    assert SENSITIVE_MARKER not in str(exc_info.value)
    assert SENSITIVE_MARKER not in caplog.text
    assert FAKE_API_KEY not in caplog.text


def test_retryable_status_exhaustion_returns_final_raw_response() -> None:
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            429,
            text="upstream raw body",
            headers={"x-groq-diagnostic": "final"},
        )

    sleeps: list[float] = []
    with make_transport(handler, sleeps=sleeps) as transport:
        response = transport.post_chat_completion({"model": DEFAULT_GROQ_MODEL})

    assert calls == 3
    assert sleeps == [0.5, 1.0]
    assert isinstance(response, httpx.Response)
    assert response.status_code == 429
    assert response.headers["x-groq-diagnostic"] == "final"
    assert response.text == "upstream raw body"
    with pytest.raises(AIProviderError):
        parse_groq_findings_response(response)


@pytest.mark.parametrize("max_retries,expected_calls", [(0, 1), (2, 3)])
def test_zero_or_bounded_retries_on_transport_failure(
    max_retries: int, expected_calls: int
) -> None:
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ConnectError("connection refused")

    sleeps: list[float] = []
    with (
        make_transport(
            handler, config=make_config(max_retries=max_retries), sleeps=sleeps
        ) as transport,
        pytest.raises(AIProviderError) as exc_info,
    ):
        transport.post_chat_completion({"model": DEFAULT_GROQ_MODEL})

    assert calls == expected_calls
    assert sleeps == [0.5, 1.0][:max_retries]
    assert exc_info.value.__cause__ is None


def test_zero_configured_retries_on_retryable_status() -> None:
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429, text="rate limited")

    sleeps: list[float] = []
    with make_transport(
        handler, config=make_config(max_retries=0), sleeps=sleeps
    ) as transport:
        response = transport.post_chat_completion({"model": DEFAULT_GROQ_MODEL})

    assert calls == 1
    assert sleeps == []
    assert response.status_code == 429
    assert response.text == "rate limited"


@pytest.mark.parametrize(
    ("header", "expected_delay"),
    [("0", 0.0), ("3", 3.0), ("0000000009", 9.0), ("9999999999", 30.0)],
)
def test_valid_retry_after_respected_with_finite_cap(
    header: str, expected_delay: float
) -> None:
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": header})
        return httpx.Response(200, text="ok")

    sleeps: list[float] = []
    with make_transport(handler, sleeps=sleeps) as transport:
        response = transport.post_chat_completion({"model": DEFAULT_GROQ_MODEL})

    assert calls == 2
    assert sleeps == [expected_delay]
    assert response.status_code == 200


@pytest.mark.parametrize(
    "header",
    [
        "-5",
        "1.5",
        "abc",
        "",
        "   ",
        "Wed, 21 Oct 2015 07:28:00 GMT",
        "999999999999999999999999999999",
        "+5",
        "12 3",
    ],
)
def test_malformed_negative_or_untrusted_retry_after_uses_bounded_backoff(
    header: str,
) -> None:
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": header})
        return httpx.Response(200, text="ok")

    sleeps: list[float] = []
    with make_transport(handler, sleeps=sleeps) as transport:
        response = transport.post_chat_completion({"model": DEFAULT_GROQ_MODEL})

    assert calls == 2
    assert sleeps == [0.5]
    assert response.status_code == 200


def test_backoff_delay_is_bounded_at_maximum_allowed_retries() -> None:
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ConnectError("connection refused")

    sleeps: list[float] = []
    with (
        make_transport(
            handler,
            config=make_config(max_retries=MAX_ANALYSIS_PROVIDER_RETRIES),
            sleeps=sleeps,
        ) as transport,
        pytest.raises(AIProviderError),
    ):
        transport.post_chat_completion({"model": DEFAULT_GROQ_MODEL})

    assert calls == MAX_ANALYSIS_PROVIDER_RETRIES + 1
    assert sleeps == [0.5, 1.0, 2.0, 4.0, 8.0]
    assert max(sleeps) <= 8.0


@pytest.mark.parametrize("status", [401, 404])
def test_retry_after_ignored_on_non_retryable_status(
    status: int, caplog: pytest.LogCaptureFixture
) -> None:
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            status,
            text=f"private response body {SENSITIVE_MARKER}",
            headers={"Retry-After": "10"},
        )

    sleeps: list[float] = []
    with (
        caplog.at_level(logging.DEBUG),
        make_transport(handler, sleeps=sleeps) as transport,
    ):
        response = transport.post_chat_completion({"model": DEFAULT_GROQ_MODEL})

    assert calls == 1
    assert sleeps == []
    assert response.status_code == status
    assert SENSITIVE_MARKER not in caplog.text
    assert FAKE_API_KEY not in caplog.text


def test_non_transport_httpx_error_not_retried(
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.DecodingError(f"bad encoding with {SENSITIVE_MARKER}")

    sleeps: list[float] = []
    with (
        caplog.at_level(logging.DEBUG),
        make_transport(handler, sleeps=sleeps) as transport,
        pytest.raises(AIProviderError) as exc_info,
    ):
        transport.post_chat_completion({"model": DEFAULT_GROQ_MODEL})

    assert calls == 1
    assert sleeps == []
    assert exc_info.value.__cause__ is None
    assert SENSITIVE_MARKER not in str(exc_info.value)
    assert SENSITIVE_MARKER not in caplog.text


def test_no_credential_body_or_exception_message_leakage(
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls = 0
    payload = {
        "model": DEFAULT_GROQ_MODEL,
        "messages": [{"role": "user", "content": SENSITIVE_MARKER}],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert FAKE_API_KEY.encode() not in request.content
        if calls < 3:
            raise httpx.ConnectError(f"upstream leaked {SENSITIVE_MARKER}")
        return httpx.Response(429, text=f"response leaked {SENSITIVE_MARKER}")

    sleeps: list[float] = []
    with (
        caplog.at_level(logging.DEBUG),
        make_transport(handler, sleeps=sleeps) as transport,
    ):
        response = transport.post_chat_completion(payload)

    assert calls == 3
    assert sleeps == [0.5, 1.0]
    assert response.status_code == 429
    assert SENSITIVE_MARKER not in caplog.text
    assert FAKE_API_KEY not in caplog.text
    assert SENSITIVE_MARKER not in str(response)
    assert FAKE_API_KEY not in repr(transport)


def test_caller_payload_not_mutated_across_retries() -> None:
    payload: dict[str, Any] = {
        "model": DEFAULT_GROQ_MODEL,
        "messages": [{"role": "user", "content": "Review this snippet."}],
        "response_format": {"type": "json_schema"},
    }
    original = json.dumps(payload, sort_keys=True)
    calls = 0
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        bodies.append(json.loads(request.content))
        if calls == 1:
            return httpx.Response(429, text="transient")
        raise httpx.ConnectError("connection refused")

    sleeps: list[float] = []
    with (
        make_transport(handler, sleeps=sleeps) as transport,
        pytest.raises(AIProviderError),
    ):
        transport.post_chat_completion(payload)

    assert calls == 3
    assert bodies == [payload, payload, payload]
    assert json.dumps(payload, sort_keys=True) == original


def test_client_lifecycle_unchanged_with_retries() -> None:
    clients: list[httpx.Client] = []

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(429, text="retryable")

    transport = make_transport(
        handler,
        config=make_config(max_retries=1),
        sleeps=[],
        clients=clients,
    )
    assert transport.is_closed is False
    assert clients[0].is_closed is False
    assert (
        transport.post_chat_completion({"model": DEFAULT_GROQ_MODEL}).status_code == 429
    )

    transport.close()
    transport.close()
    assert transport.is_closed is True
    assert clients[0].is_closed is True
    with pytest.raises(RuntimeError, match="closed"):
        transport.post_chat_completion({"model": DEFAULT_GROQ_MODEL})
    with pytest.raises(RuntimeError, match="closed"), transport:
        pass


def test_invalid_max_retries_rejected_before_client_creation_or_request() -> None:
    clients: list[httpx.Client] = []
    requests: list[httpx.Request] = []
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text="{}")

    factory = make_factory(handler, clients)

    for retries in (
        -1,
        -10,
        True,
        False,
        "2",
        1.5,
        MAX_ANALYSIS_PROVIDER_RETRIES + 1,
        10**9,
    ):
        config = make_config()
        object.__setattr__(config, "max_retries", retries)
        with pytest.raises(ValueError, match="max_retries"):
            GroqHttpTransport(config, factory, sleep=sleeps.append)

    with pytest.raises(TypeError, match="sleep must be callable"):
        GroqHttpTransport(make_config(), factory, sleep="not-callable")  # type: ignore[arg-type]

    assert clients == []
    assert requests == []
    assert sleeps == []
