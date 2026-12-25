import pytest
from pydantic import ValidationError

from app.core.config import Settings


def _settings(**overrides) -> Settings:
    base = {
        "DATABASE_URL": "mysql+pymysql://test_user:test_pass@localhost:3306/test_codevanta",
    }
    base.update(overrides)
    return Settings(**base)


def test_worker_settings_defaults() -> None:
    settings = _settings()

    assert settings.WORKER_POLL_INTERVAL_SECONDS == 5
    assert settings.WORKER_LEASE_SECONDS == 300
    assert settings.WORKER_SHUTDOWN_GRACE_SECONDS == 30
    assert settings.WORKER_ID == ""


def test_worker_settings_accept_valid_custom_values() -> None:
    settings = _settings(
        WORKER_POLL_INTERVAL_SECONDS=1.5,
        WORKER_LEASE_SECONDS=120,
        WORKER_SHUTDOWN_GRACE_SECONDS=0,
        WORKER_ID="worker-01.alpha_:A",
    )

    assert settings.WORKER_POLL_INTERVAL_SECONDS == 1.5
    assert settings.WORKER_LEASE_SECONDS == 120
    assert settings.WORKER_SHUTDOWN_GRACE_SECONDS == 0
    assert settings.WORKER_ID == "worker-01.alpha_:A"


@pytest.mark.parametrize("value", [0, -1, 60.1, 61])
def test_worker_poll_interval_boundaries_and_invalid_values(value: object) -> None:
    with pytest.raises(ValidationError) as exc:
        _settings(WORKER_POLL_INTERVAL_SECONDS=value)

    assert "WORKER_POLL_INTERVAL_SECONDS" in str(exc.value)


@pytest.mark.parametrize("value", [0.1, 60])
def test_worker_poll_interval_accepts_boundaries(value: float) -> None:
    settings = _settings(WORKER_POLL_INTERVAL_SECONDS=value, WORKER_LEASE_SECONDS=120)

    assert settings.WORKER_POLL_INTERVAL_SECONDS == value


@pytest.mark.parametrize("value", [0, -1, 3601])
def test_worker_lease_boundaries_and_invalid_values(value: object) -> None:
    with pytest.raises(ValidationError) as exc:
        _settings(WORKER_LEASE_SECONDS=value)

    assert "WORKER_LEASE_SECONDS" in str(exc.value)


@pytest.mark.parametrize("value", [1, 3600])
def test_worker_lease_accepts_boundaries(value: int) -> None:
    settings = _settings(WORKER_POLL_INTERVAL_SECONDS=0.5, WORKER_LEASE_SECONDS=value)

    assert settings.WORKER_LEASE_SECONDS == value


def test_worker_lease_must_be_greater_than_poll_interval() -> None:
    with pytest.raises(ValidationError) as exc:
        _settings(WORKER_POLL_INTERVAL_SECONDS=10, WORKER_LEASE_SECONDS=10)

    assert (
        "WORKER_LEASE_SECONDS must be greater than WORKER_POLL_INTERVAL_SECONDS"
        in str(exc.value)
    )

    with pytest.raises(ValidationError) as exc:
        _settings(WORKER_POLL_INTERVAL_SECONDS=10, WORKER_LEASE_SECONDS=9)

    assert (
        "WORKER_LEASE_SECONDS must be greater than WORKER_POLL_INTERVAL_SECONDS"
        in str(exc.value)
    )


@pytest.mark.parametrize("value", [-1, 301])
def test_worker_shutdown_grace_boundaries(value: object) -> None:
    with pytest.raises(ValidationError) as exc:
        _settings(WORKER_SHUTDOWN_GRACE_SECONDS=value)

    assert "WORKER_SHUTDOWN_GRACE_SECONDS must be between 0 and 300 seconds" in str(
        exc.value
    )


@pytest.mark.parametrize("value", [0, 300])
def test_worker_shutdown_grace_accepts_boundaries(value: int) -> None:
    settings = _settings(WORKER_SHUTDOWN_GRACE_SECONDS=value)

    assert settings.WORKER_SHUTDOWN_GRACE_SECONDS == value


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("WORKER_POLL_INTERVAL_SECONDS", True),
        ("WORKER_POLL_INTERVAL_SECONDS", False),
        ("WORKER_LEASE_SECONDS", True),
        ("WORKER_LEASE_SECONDS", False),
        ("WORKER_SHUTDOWN_GRACE_SECONDS", True),
        ("WORKER_SHUTDOWN_GRACE_SECONDS", False),
    ],
)
def test_worker_numeric_settings_reject_booleans(field: str, value: bool) -> None:
    with pytest.raises(ValidationError) as exc:
        _settings(**{field: value})

    assert field in str(exc.value)


def test_worker_id_is_trimmed_and_empty_allowed() -> None:
    settings = _settings(WORKER_ID="  worker-1  ")
    assert settings.WORKER_ID == "worker-1"

    empty = _settings(WORKER_ID="   ")
    assert empty.WORKER_ID == ""


@pytest.mark.parametrize("value", ["worker_1", "worker:01", "A-b.c_d:9", "a" * 64])
def test_worker_id_accepts_valid_values(value: str) -> None:
    settings = _settings(WORKER_ID=value)

    assert settings.WORKER_ID == value


@pytest.mark.parametrize(
    "value", ["worker 1", "worker/1", "worker@host", "worker\n1", "worker\t1"]
)
def test_worker_id_rejects_invalid_characters(value: str) -> None:
    with pytest.raises(ValidationError) as exc:
        _settings(WORKER_ID=value)

    message = str(exc.value)
    assert "WORKER_ID contains invalid characters" in message
    assert value not in message


def test_worker_id_rejects_excessive_length() -> None:
    value = "a" * 65
    with pytest.raises(ValidationError) as exc:
        _settings(WORKER_ID=value)

    message = str(exc.value)
    assert "WORKER_ID must be 64 characters or fewer" in message
    assert value not in message


def test_existing_settings_construction_compatibility() -> None:
    settings = Settings(
        APP_NAME="Codevanta",
        APP_ENV="development",
        APP_VERSION="1.0.0",
        DEBUG=False,
        SQL_ECHO=False,
        API_V1_PREFIX="/api/v1",
        CORS_ORIGINS=["http://localhost:5173"],
        DATABASE_URL="mysql+pymysql://test_user:test_pass@localhost:3306/test_codevanta",
    )

    assert settings.APP_NAME == "Codevanta"
    assert settings.API_V1_PREFIX == "/api/v1"
    assert settings.WORKER_POLL_INTERVAL_SECONDS == 5
