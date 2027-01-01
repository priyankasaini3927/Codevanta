"""Focused tests for noop/groq provider configuration validation."""

from __future__ import annotations

import pytest
from pydantic import SecretStr, ValidationError

from app.core.analysis_config import (
    APPROVED_PROVIDERS,
    DEFAULT_GROQ_MODEL,
    GROQ_API_BASE_URL,
    AIProviderConfig,
    AnalysisConfig,
    analysis_config_from_settings,
)
from app.core.config import MAX_ANALYSIS_PROVIDER_RETRIES, Settings
from app.schemas.analysis import ProviderFindingsEnvelope
from app.services.ai_provider import NoopProvider

DATABASE_URL = "mysql+pymysql://test_user:test_pass@localhost:3306/test_codevanta"
FAKE_API_KEY = "gsk_fakeTestCredentialDoNotUse1234567890"


def _settings(**overrides: object) -> Settings:
    base: dict[str, object] = {"DATABASE_URL": DATABASE_URL}
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def test_noop_remains_default_without_groq_key() -> None:
    settings = _settings()
    config = analysis_config_from_settings(settings)

    assert settings.ANALYSIS_PROVIDER == "noop"
    assert settings.ANALYSIS_GROQ_API_KEY.get_secret_value() == ""
    assert settings.ANALYSIS_GROQ_MODEL == DEFAULT_GROQ_MODEL
    assert DEFAULT_GROQ_MODEL == "openai/gpt-oss-120b"
    assert settings.ANALYSIS_PROVIDER_TIMEOUT_SECONDS == 20
    assert settings.ANALYSIS_PROVIDER_MAX_RETRIES == 2
    assert MAX_ANALYSIS_PROVIDER_RETRIES == 5
    assert APPROVED_PROVIDERS == frozenset({"noop", "groq"})
    assert GROQ_API_BASE_URL == "https://api.groq.com/openai/v1"

    assert isinstance(config, AnalysisConfig)
    assert config.ai.provider_name == "noop"
    assert config.ai.groq_api_key is None
    assert config.ai.groq_model == DEFAULT_GROQ_MODEL
    assert config.ai.timeout_seconds == 20
    assert config.ai.max_retries == 2
    assert AIProviderConfig().provider_name == "noop"

    result = NoopProvider().complete_json(None, ProviderFindingsEnvelope, config.ai)
    assert result.provider_name == "noop"
    assert result.prompt_count == 0
    assert result.candidates == []


def test_groq_accepted_when_valid_api_key_supplied() -> None:
    settings = _settings(
        ANALYSIS_PROVIDER="groq",
        ANALYSIS_GROQ_API_KEY=FAKE_API_KEY,
        ANALYSIS_GROQ_MODEL="openai/gpt-oss-20b",
        ANALYSIS_PROVIDER_TIMEOUT_SECONDS=45,
        ANALYSIS_PROVIDER_MAX_RETRIES=0,
    )
    config = analysis_config_from_settings(settings)

    assert settings.ANALYSIS_PROVIDER == "groq"
    assert settings.ANALYSIS_GROQ_API_KEY.get_secret_value() == FAKE_API_KEY
    assert config.ai.provider_name == "groq"
    assert isinstance(config.ai.groq_api_key, SecretStr)
    assert config.ai.groq_api_key.get_secret_value() == FAKE_API_KEY
    assert config.ai.groq_model == "openai/gpt-oss-20b"
    assert config.ai.timeout_seconds == 45
    assert config.ai.max_retries == 0

    direct = AIProviderConfig(
        provider_name="groq",
        groq_api_key=SecretStr(FAKE_API_KEY),
        timeout_seconds=1,
        max_retries=0,
    )
    assert direct.provider_name == "groq"
    assert direct.groq_api_key.get_secret_value() == FAKE_API_KEY


def test_groq_rejected_when_api_key_absent_or_empty() -> None:
    for settings_overrides in (
        {"ANALYSIS_PROVIDER": "groq"},
        {"ANALYSIS_PROVIDER": "groq", "ANALYSIS_GROQ_API_KEY": ""},
        {"ANALYSIS_PROVIDER": "groq", "ANALYSIS_GROQ_API_KEY": "   \t "},
    ):
        with pytest.raises(ValidationError, match="ANALYSIS_GROQ_API_KEY") as exc:
            _settings(**settings_overrides)
        assert "API_KEY" in str(exc.value)
        assert FAKE_API_KEY not in str(exc.value)

    for key in (None, SecretStr(""), SecretStr("   ")):
        with pytest.raises(ValueError, match="non-empty API key") as exc:
            AIProviderConfig(provider_name="groq", groq_api_key=key)
        assert FAKE_API_KEY not in str(exc.value)


def test_unsupported_provider_names_rejected() -> None:
    for provider in ("openai", "GROQ", "anthropic", ""):
        with pytest.raises(ValidationError):
            _settings(ANALYSIS_PROVIDER=provider)
        with pytest.raises(ValueError, match="noop or groq"):
            AIProviderConfig(provider_name=provider)


@pytest.mark.parametrize("value", [0, -1, -10, True, False, "abc", 1.5])
def test_invalid_provider_timeout_rejected(value: object) -> None:
    with pytest.raises((ValidationError, ValueError, TypeError)):
        _settings(ANALYSIS_PROVIDER_TIMEOUT_SECONDS=value)
    with pytest.raises((ValueError, TypeError)):
        AIProviderConfig(timeout_seconds=value)  # type: ignore[arg-type]


@pytest.mark.parametrize("value", [-1, -10, True, False, "abc", 1.5])
def test_invalid_provider_retries_rejected(value: object) -> None:
    with pytest.raises((ValidationError, ValueError, TypeError)):
        _settings(ANALYSIS_PROVIDER_MAX_RETRIES=value)
    with pytest.raises((ValueError, TypeError)):
        AIProviderConfig(max_retries=value)  # type: ignore[arg-type]


@pytest.mark.parametrize("retries", [0, 2, MAX_ANALYSIS_PROVIDER_RETRIES])
def test_valid_provider_timeout_and_retry_boundaries_accepted(retries: int) -> None:
    settings = _settings(
        ANALYSIS_PROVIDER_TIMEOUT_SECONDS="1",
        ANALYSIS_PROVIDER_MAX_RETRIES=str(retries),
    )
    assert settings.ANALYSIS_PROVIDER_TIMEOUT_SECONDS == 1
    assert settings.ANALYSIS_PROVIDER_MAX_RETRIES == retries

    config = analysis_config_from_settings(settings)
    assert config.ai.timeout_seconds == 1
    assert config.ai.max_retries == retries

    direct = AIProviderConfig(max_retries=retries)
    assert direct.max_retries == retries


@pytest.mark.parametrize("retries", [MAX_ANALYSIS_PROVIDER_RETRIES + 1, 100, 10**9])
def test_provider_max_retries_upper_bound_rejected(retries: int) -> None:
    with pytest.raises(ValidationError, match="ANALYSIS_PROVIDER_MAX_RETRIES"):
        _settings(ANALYSIS_PROVIDER_MAX_RETRIES=retries)
    with pytest.raises(ValueError, match="max_retries cannot exceed"):
        AIProviderConfig(max_retries=retries)


def test_settings_rejects_string_retries_above_bound() -> None:
    with pytest.raises(ValidationError, match="ANALYSIS_PROVIDER_MAX_RETRIES"):
        _settings(ANALYSIS_PROVIDER_MAX_RETRIES=str(MAX_ANALYSIS_PROVIDER_RETRIES + 1))


def test_api_key_masked_in_representations_and_public_serialization() -> None:
    settings = _settings(
        ANALYSIS_PROVIDER="groq",
        ANALYSIS_GROQ_API_KEY=FAKE_API_KEY,
    )
    config = analysis_config_from_settings(settings)

    for rendered in (
        repr(settings),
        str(settings),
        str(settings.model_dump()),
        settings.model_dump_json(),
        repr(config.ai),
        str(config.ai),
        repr(config),
        str(config),
    ):
        assert FAKE_API_KEY not in rendered

    assert "**********" in repr(settings)
    assert "**********" in settings.model_dump_json()
    assert "<redacted>" in repr(config.ai)
    assert "<redacted>" in repr(config)
    assert "<unset>" in repr(AIProviderConfig())


def test_groq_model_and_key_type_validation() -> None:
    with pytest.raises(ValidationError, match="ANALYSIS_GROQ_MODEL"):
        _settings(ANALYSIS_GROQ_MODEL="bad model/name!")
    with pytest.raises(ValueError, match="groq_model"):
        AIProviderConfig(groq_model="bad model/name!")
    with pytest.raises(TypeError, match="SecretStr"):
        AIProviderConfig(provider_name="groq", groq_api_key=FAKE_API_KEY)  # type: ignore[arg-type]

    custom = AIProviderConfig(groq_model="openai/gpt-oss-120b")
    assert custom.groq_model == "openai/gpt-oss-120b"


def test_groq_settings_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANALYSIS_PROVIDER", "groq")
    monkeypatch.setenv("ANALYSIS_GROQ_API_KEY", FAKE_API_KEY)
    monkeypatch.setenv("ANALYSIS_PROVIDER_TIMEOUT_SECONDS", "30")
    monkeypatch.setenv("ANALYSIS_PROVIDER_MAX_RETRIES", "1")

    settings = _settings()
    config = analysis_config_from_settings(settings)

    assert settings.ANALYSIS_PROVIDER == "groq"
    assert isinstance(settings.ANALYSIS_GROQ_API_KEY, SecretStr)
    assert settings.ANALYSIS_GROQ_API_KEY.get_secret_value() == FAKE_API_KEY
    assert config.ai.provider_name == "groq"
    assert config.ai.timeout_seconds == 30
    assert config.ai.max_retries == 1
    assert FAKE_API_KEY not in repr(config.ai)
