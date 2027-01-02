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
    settings = _settings(
        WORKER_POLL_INTERVAL_SECONDS=0.5,
        WORKER_LEASE_SECONDS=value,
        WORKER_HEARTBEAT_CONNECT_TIMEOUT_SECONDS=0.05,
        WORKER_HEARTBEAT_READ_TIMEOUT_SECONDS=0.05,
        WORKER_HEARTBEAT_WRITE_TIMEOUT_SECONDS=0.05,
        WORKER_HEARTBEAT_POOL_TIMEOUT_SECONDS=0.05,
    )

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


def test_worker_and_heartbeat_engine_defaults() -> None:
    settings = _settings()

    assert settings.WORKER_DB_CONNECT_TIMEOUT_SECONDS == 10
    assert settings.WORKER_DB_READ_TIMEOUT_SECONDS == 60
    assert settings.WORKER_DB_WRITE_TIMEOUT_SECONDS == 60
    assert settings.WORKER_DB_POOL_TIMEOUT_SECONDS == 10
    assert settings.WORKER_DB_POOL_SIZE == 3
    assert settings.WORKER_DB_MAX_OVERFLOW == 5

    assert settings.WORKER_HEARTBEAT_CONNECT_TIMEOUT_SECONDS == 2
    assert settings.WORKER_HEARTBEAT_READ_TIMEOUT_SECONDS == 2
    assert settings.WORKER_HEARTBEAT_WRITE_TIMEOUT_SECONDS == 2
    assert settings.WORKER_HEARTBEAT_POOL_TIMEOUT_SECONDS == 1
    assert settings.WORKER_HEARTBEAT_POOL_SIZE == 1
    assert settings.WORKER_HEARTBEAT_MAX_OVERFLOW == 0


@pytest.mark.parametrize(
    "field",
    [
        "WORKER_DB_CONNECT_TIMEOUT_SECONDS",
        "WORKER_DB_READ_TIMEOUT_SECONDS",
        "WORKER_DB_WRITE_TIMEOUT_SECONDS",
        "WORKER_DB_POOL_TIMEOUT_SECONDS",
        "WORKER_HEARTBEAT_CONNECT_TIMEOUT_SECONDS",
        "WORKER_HEARTBEAT_READ_TIMEOUT_SECONDS",
        "WORKER_HEARTBEAT_WRITE_TIMEOUT_SECONDS",
        "WORKER_HEARTBEAT_POOL_TIMEOUT_SECONDS",
    ],
)
@pytest.mark.parametrize("value", [0, -1, float("inf"), float("nan"), True, "bad"])
def test_worker_timeout_fields_reject_non_finite_non_positive_and_booleans(
    field: str, value: object
) -> None:
    with pytest.raises(ValidationError) as exc:
        _settings(**{field: value})

    assert field in str(exc.value)


@pytest.mark.parametrize(
    "field",
    [
        "WORKER_DB_CONNECT_TIMEOUT_SECONDS",
        "WORKER_HEARTBEAT_CONNECT_TIMEOUT_SECONDS",
    ],
)
def test_connect_timeout_rejects_values_above_pymysql_maximum(field: str) -> None:
    with pytest.raises(ValidationError, match="cannot exceed 31536000"):
        _settings(**{field: 31_536_001})


def test_worker_connect_timeout_accepts_pymysql_maximum() -> None:
    settings = _settings(WORKER_DB_CONNECT_TIMEOUT_SECONDS=31_536_000)
    assert settings.WORKER_DB_CONNECT_TIMEOUT_SECONDS == 31_536_000


@pytest.mark.parametrize(
    "field", ["WORKER_DB_POOL_SIZE", "WORKER_HEARTBEAT_POOL_SIZE"]
)
@pytest.mark.parametrize("value", [0, -1, True, "1.5"])
def test_worker_pool_size_validation(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        _settings(**{field: value})


@pytest.mark.parametrize(
    "field", ["WORKER_DB_MAX_OVERFLOW", "WORKER_HEARTBEAT_MAX_OVERFLOW"]
)
@pytest.mark.parametrize("value", [-1, True, "nope"])
def test_worker_max_overflow_validation(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        _settings(**{field: value})


@pytest.mark.parametrize(
    "field",
    [
        "WORKER_HEARTBEAT_CONNECT_TIMEOUT_SECONDS",
        "WORKER_HEARTBEAT_READ_TIMEOUT_SECONDS",
        "WORKER_HEARTBEAT_WRITE_TIMEOUT_SECONDS",
        "WORKER_HEARTBEAT_POOL_TIMEOUT_SECONDS",
    ],
)
def test_heartbeat_timeout_budget_rejects_values_too_large_for_shutdown_grace(
    field: str,
) -> None:
    with pytest.raises(ValidationError, match="WORKER_SHUTDOWN_GRACE_SECONDS"):
        _settings(**{field: 20})

    # Configuration heuristic only; these values are not a hard deadline.
    settings = _settings(**{field: 2, "WORKER_SHUTDOWN_GRACE_SECONDS": 30})
    assert getattr(settings, field) == 2


@pytest.mark.parametrize(
    "field",
    [
        "WORKER_HEARTBEAT_CONNECT_TIMEOUT_SECONDS",
        "WORKER_HEARTBEAT_READ_TIMEOUT_SECONDS",
        "WORKER_HEARTBEAT_WRITE_TIMEOUT_SECONDS",
        "WORKER_HEARTBEAT_POOL_TIMEOUT_SECONDS",
    ],
)
def test_heartbeat_timeout_budget_rejects_values_too_large_for_lease(field: str) -> None:
    with pytest.raises(ValidationError, match="WORKER_LEASE_SECONDS"):
        _settings(WORKER_SHUTDOWN_GRACE_SECONDS=0, **{field: 200})


def test_worker_pool_timeout_must_be_smaller_than_shutdown_grace() -> None:
    tight_heartbeat = {
        "WORKER_HEARTBEAT_CONNECT_TIMEOUT_SECONDS": 0.2,
        "WORKER_HEARTBEAT_READ_TIMEOUT_SECONDS": 0.2,
        "WORKER_HEARTBEAT_WRITE_TIMEOUT_SECONDS": 0.2,
        "WORKER_HEARTBEAT_POOL_TIMEOUT_SECONDS": 0.1,
    }
    with pytest.raises(ValidationError, match="WORKER_DB_POOL_TIMEOUT_SECONDS"):
        _settings(WORKER_SHUTDOWN_GRACE_SECONDS=5, **tight_heartbeat)

    settings = _settings(
        WORKER_SHUTDOWN_GRACE_SECONDS=5,
        WORKER_DB_POOL_TIMEOUT_SECONDS=1,
        **tight_heartbeat,
    )
    assert settings.WORKER_DB_POOL_TIMEOUT_SECONDS == 1


@pytest.mark.parametrize(
    "query",
    [
        "?connect_timeout=5",
        "?read_timeout=5",
        "?write_timeout=5",
        "?connect_timeout=5&read_timeout=5",
    ],
)
def test_database_url_duplicate_pymysql_timeout_args_are_rejected(query: str) -> None:
    with pytest.raises(ValidationError, match="DATABASE_URL must not specify"):
        _settings(
            DATABASE_URL=f"mysql+pymysql://test_user:test_pass@localhost:3306/test_codevanta{query}"
        )


def test_worker_timeout_settings_accept_fractional_strings() -> None:
    settings = _settings(
        WORKER_HEARTBEAT_READ_TIMEOUT_SECONDS="0.25",
        WORKER_HEARTBEAT_POOL_TIMEOUT_SECONDS="0.5",
        WORKER_DB_POOL_TIMEOUT_SECONDS="2.5",
        WORKER_DB_POOL_SIZE="4",
        WORKER_HEARTBEAT_MAX_OVERFLOW="0",
    )

    assert settings.WORKER_HEARTBEAT_READ_TIMEOUT_SECONDS == 0.25
    assert settings.WORKER_HEARTBEAT_POOL_TIMEOUT_SECONDS == 0.5
    assert settings.WORKER_DB_POOL_TIMEOUT_SECONDS == 2.5
    assert settings.WORKER_DB_POOL_SIZE == 4
    assert settings.WORKER_HEARTBEAT_MAX_OVERFLOW == 0
