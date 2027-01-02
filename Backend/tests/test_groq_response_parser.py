"""Focused tests for strict Groq structured response parsing."""

from __future__ import annotations

import json
import logging
from typing import Any

import httpx
import pytest

from app.core.analysis_config import DEFAULT_GROQ_MODEL
from app.services.ai_provider import AIProviderError
from app.services.groq_response_parser import parse_groq_findings_response

FAKE_API_KEY = "gsk_fakeParserCredentialDoNotUse987654321"
SENSITIVE_MARKER = "SENSITIVE_RESPONSE_BODY_MARKER_DO_NOT_LOG"


def make_response(
    body: Any = None,
    *,
    status_code: int = 200,
    content: bytes | None = None,
    text: str | None = None,
) -> httpx.Response:
    if content is not None:
        response = httpx.Response(status_code, content=content)
    elif text is not None:
        response = httpx.Response(status_code, text=text)
    else:
        response = httpx.Response(status_code, json=body)
    response.request = httpx.Request(
        "POST", "https://api.groq.com/openai/v1/chat/completions"
    )
    return response


def make_finding(**overrides: Any) -> dict[str, Any]:
    finding: dict[str, Any] = {
        "source": "ai",
        "rule_id": "AI001",
        "title": "Fake finding",
        "description": "A safe fabricated description.",
        "file_path": "pkg/a.py",
        "line_number": 3,
        "severity": "medium",
        "category": "security",
        "confidence": "medium",
        "evidence_excerpt_redacted": "print(1)",
    }
    finding.update(overrides)
    return finding


def make_chat_completion(
    content: Any,
    *,
    finish_reason: Any = "stop",
    refusal: Any = None,
    role: Any = "assistant",
) -> dict[str, Any]:
    choice: dict[str, Any] = {
        "index": 0,
        "message": {
            "role": role,
            "content": content,
            "refusal": refusal,
        },
        "finish_reason": finish_reason,
        "logprobs": None,
    }
    return {
        "id": "chatcmpl-fake-parser-response",
        "object": "chat.completion",
        "created": 1730241104,
        "model": DEFAULT_GROQ_MODEL,
        "choices": [choice],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }


def content_json(findings: list[dict[str, Any]]) -> str:
    return json.dumps({"findings": findings})


def assert_safe_rejection(
    response: Any,
    caplog: pytest.LogCaptureFixture | None = None,
) -> None:
    with pytest.raises(AIProviderError) as exc_info:
        parse_groq_findings_response(response, provider_model=DEFAULT_GROQ_MODEL)

    error = exc_info.value
    assert error.__cause__ is None
    assert error.__suppress_context__ is True
    assert FAKE_API_KEY not in str(error)
    assert SENSITIVE_MARKER not in str(error)
    if caplog is not None:
        logged = "\n".join(record.getMessage() for record in caplog.records)
        assert FAKE_API_KEY not in logged
        assert SENSITIVE_MARKER not in logged


def test_valid_response_with_empty_findings_list() -> None:
    response = make_response(make_chat_completion(content_json([])))

    result = parse_groq_findings_response(response, provider_model=DEFAULT_GROQ_MODEL)

    assert result.provider_name == "groq"
    assert result.provider_model == DEFAULT_GROQ_MODEL
    assert result.candidates == []
    assert result.unavailable is False
    assert result.prompt_count == 0


def test_valid_response_with_one_finding() -> None:
    finding = make_finding()
    response = make_response(make_chat_completion(content_json([finding])))

    result = parse_groq_findings_response(response, provider_model=DEFAULT_GROQ_MODEL)

    assert len(result.candidates) == 1
    candidate = result.candidates[0]
    assert candidate.source == "ai"
    assert candidate.rule_id == "AI001"
    assert candidate.title == finding["title"]
    assert candidate.description == finding["description"]
    assert candidate.file_path == "pkg/a.py"
    assert candidate.line_number == 3
    assert candidate.severity == "medium"
    assert candidate.category == "security"
    assert candidate.confidence == "medium"
    assert candidate.evidence_excerpt_redacted == "print(1)"


def test_valid_response_with_multiple_findings_preserves_order() -> None:
    first = make_finding(rule_id="AI001", file_path="pkg/a.py")
    second = make_finding(
        rule_id="AI002",
        title="Second finding",
        file_path="pkg/b.py",
        line_number=42,
        severity="high",
        category="correctness",
        confidence="high",
    )
    response = make_response(make_chat_completion(content_json([first, second])))

    result = parse_groq_findings_response(response)

    assert [item.rule_id for item in result.candidates] == ["AI001", "AI002"]
    assert [item.file_path for item in result.candidates] == ["pkg/a.py", "pkg/b.py"]
    assert [item.source for item in result.candidates] == ["ai", "ai"]
    assert result.candidates[1].severity == "high"
    assert result.candidates[1].category == "correctness"
    assert result.provider_model == ""


@pytest.mark.parametrize(
    "body",
    [
        {"object": "chat.completion", "model": DEFAULT_GROQ_MODEL},
        {"choices": []},
        {"choices": "not-a-list"},
        {"choices": None},
        {"choices": ["not-an-object"]},
        {"choices": [{"index": 0, "finish_reason": "stop"}]},
        {"choices": [{"index": 0, "finish_reason": "stop", "message": "bad"}]},
    ],
)
def test_missing_or_unexpected_response_structure(body: dict[str, Any]) -> None:
    assert_safe_rejection(make_response(body))


def test_multiple_choices_are_rejected() -> None:
    body = make_chat_completion(content_json([]))
    body["choices"].append(dict(body["choices"][0]))

    assert_safe_rejection(make_response(body))


@pytest.mark.parametrize(
    "content",
    [
        None,
        123,
        True,
        ["findings"],
        {"not": "a-string"},
        "",
        "   \n\t  ",
    ],
)
def test_null_non_string_or_empty_content(content: Any) -> None:
    assert_safe_rejection(make_response(make_chat_completion(content)))


def test_missing_content_key() -> None:
    body = make_chat_completion("")
    del body["choices"][0]["message"]["content"]

    assert_safe_rejection(make_response(body))


def test_explicit_assistant_role_is_accepted() -> None:
    body = make_chat_completion(content_json([make_finding()]), role="assistant")

    result = parse_groq_findings_response(make_response(body))

    assert len(result.candidates) == 1
    assert result.candidates[0].source == "ai"


@pytest.mark.parametrize("role", ["user", "system", "tool", "Assistant", "", None, 42])
def test_unexpected_message_role_is_rejected(
    role: Any, caplog: pytest.LogCaptureFixture
) -> None:
    body = make_chat_completion(
        f'{{"findings": [{{"description": "{SENSITIVE_MARKER}"}}]}}',
        role=role,
    )

    with caplog.at_level(logging.WARNING):
        assert_safe_rejection(make_response(body), caplog)

    assert len(caplog.records) == 1
    assert "unexpected_role" in caplog.records[0].getMessage()


def test_missing_message_role_is_rejected(caplog: pytest.LogCaptureFixture) -> None:
    body = make_chat_completion(content_json([]))
    del body["choices"][0]["message"]["role"]

    with caplog.at_level(logging.WARNING):
        assert_safe_rejection(make_response(body), caplog)

    assert len(caplog.records) == 1
    assert "unexpected_role" in caplog.records[0].getMessage()


@pytest.mark.parametrize(
    "raw_text",
    [
        "<html>upstream error</html>",
        "not-json",
        f'{{"choices": [{{"message": {{"content": "{SENSITIVE_MARKER} {FAKE_API_KEY}"}}}}]',
    ],
)
def test_malformed_outer_json(raw_text: str, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        assert_safe_rejection(make_response(text=raw_text), caplog)


@pytest.mark.parametrize(
    "content",
    [
        "{malformed-json",
        f'{{"findings": ["{SENSITIVE_MARKER}", "{FAKE_API_KEY}"',
        "",
    ],
)
def test_malformed_inner_json(content: str, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        assert_safe_rejection(make_response(make_chat_completion(content)), caplog)


@pytest.mark.parametrize("body", [[], "text", 42, None, True])
def test_unexpected_top_level_json_type(body: Any) -> None:
    assert_safe_rejection(make_response(body))


@pytest.mark.parametrize("content", ["[]", '"findings"', "42", "null", "true"])
def test_unexpected_content_json_type(content: str) -> None:
    assert_safe_rejection(make_response(make_chat_completion(content)))


@pytest.mark.parametrize(
    "findings",
    [
        [make_finding(severity="catastrophic")],
        [make_finding(file_path="../secret.py")],
        [make_finding(file_path="pkg\\a.py")],
        [make_finding(source="ruff")],
        [make_finding(evidence_digest="not-a-sha256")],
        [{"source": "ai"}],
        [make_finding(unexpected_field="leak")],
        [make_finding(rule_id="")],
    ],
)
def test_schema_invalid_finding(findings: list[dict[str, Any]]) -> None:
    assert_safe_rejection(make_response(make_chat_completion(content_json(findings))))


def test_findings_limit_enforced_by_schema() -> None:
    findings = [make_finding(rule_id=f"AI{index:03d}") for index in range(1001)]

    assert_safe_rejection(make_response(make_chat_completion(content_json(findings))))


@pytest.mark.parametrize(
    "reason",
    ["length", "tool_calls", "function_call", "content_filter", None],
)
def test_unsupported_finish_reason_is_rejected(reason: Any) -> None:
    body = make_chat_completion(content_json([]), finish_reason=reason)
    if reason is None:
        del body["choices"][0]["finish_reason"]

    assert_safe_rejection(make_response(body))


def test_refusal_is_rejected_but_explicit_null_refusal_is_accepted() -> None:
    refused = make_chat_completion(
        f'{{"findings": [{{"description": "{SENSITIVE_MARKER}"}}]}}',
        refusal=f"I cannot assist with this request. {FAKE_API_KEY}",
    )
    assert_safe_rejection(make_response(refused))

    accepted = make_chat_completion(content_json([]), refusal=None)
    result = parse_groq_findings_response(make_response(accepted))

    assert result.candidates == []


@pytest.mark.parametrize("status_code", [400, 401, 429, 500, 503])
def test_unsuccessful_http_response_is_rejected(status_code: int) -> None:
    assert_safe_rejection(make_response(status_code=status_code, text=SENSITIVE_MARKER))


def test_non_httpx_response_is_rejected() -> None:
    assert_safe_rejection({"choices": []})


def test_response_is_not_mutated_and_errors_never_leak_sensitive_data(
    caplog: pytest.LogCaptureFixture,
) -> None:
    valid_body = make_chat_completion(content_json([make_finding()]))
    response = make_response(valid_body)
    before = (
        response.status_code,
        dict(response.headers),
        response.content,
        response.request,
    )

    with caplog.at_level(logging.WARNING):
        result = parse_groq_findings_response(response)

    assert len(result.candidates) == 1
    assert (
        response.status_code,
        dict(response.headers),
        response.content,
        response.request,
    ) == before
    assert not caplog.records

    bad_body = make_chat_completion(
        f'{{"findings": [{{"rule_id": "{FAKE_API_KEY}", "description": "{SENSITIVE_MARKER}"}}]}}'
    )
    bad_response = make_response(bad_body)
    bad_before = (
        bad_response.status_code,
        dict(bad_response.headers),
        bad_response.content,
        bad_response.request,
    )

    with caplog.at_level(logging.WARNING):
        assert_safe_rejection(bad_response, caplog)

    assert (
        bad_response.status_code,
        dict(bad_response.headers),
        bad_response.content,
        bad_response.request,
    ) == bad_before
    assert len(caplog.records) == 1
    assert "invalid_schema" in caplog.records[0].getMessage()
