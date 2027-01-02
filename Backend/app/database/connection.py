from sqlalchemy import create_engine, event
from sqlalchemy.engine import URL, Engine, make_url

from app.core.config import Settings
from app.core.config import settings as configured_settings

# All persisted datetimes are naive UTC. Model defaults use ``func.now()``, so
# MySQL must evaluate that function in UTC too; otherwise application-written
# ``available_at``/lease timestamps and DB-written ``created_at``/``updated_at``
# differ by the server's local offset (IST on the current host).
MYSQL_UTC_TIME_ZONE = "+00:00"
_MYSQL_UTC_SESSION_STATEMENT = f"SET time_zone = '{MYSQL_UTC_TIME_ZONE}'"
_MYSQL_DIALECTS = frozenset({"mysql", "mariadb"})
_PYMYSQL_TIMEOUT_KEYS = frozenset({"connect_timeout", "read_timeout", "write_timeout"})


def set_mysql_session_utc(dbapi_connection, connection_record=None) -> None:
    """Force a freshly checked-out MySQL connection to UTC.

    This is a DBAPI-level ``connect`` listener. It issues a session
    configuration statement and never touches table data.
    """
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute(_MYSQL_UTC_SESSION_STATEMENT)
    finally:
        cursor.close()


def register_mysql_utc(engine: Engine) -> bool:
    """Attach the UTC-session listener to MySQL engines only.

    Returns True when the listener is installed. Registration is idempotent,
    so calling this more than once never issues the statement twice per
    DBAPI connection. SQLite/other backends are left untouched.
    """
    if engine.dialect.name not in _MYSQL_DIALECTS:
        return False
    if event.contains(engine, "connect", set_mysql_session_utc):
        return True
    event.listen(engine, "connect", set_mysql_session_utc)
    return True


def create_configured_engine(url, **kwargs) -> Engine:
    """Create an engine with the shared MySQL UTC-session contract applied.

    Runtime sessions, Alembic, and opt-in test helpers must all use this
    factory so every MySQL connection pool receives UTC configuration.
    """
    engine = create_engine(url, **kwargs)
    register_mysql_utc(engine)
    return engine


engine = create_configured_engine(
    configured_settings.DATABASE_URL,
    pool_pre_ping=True,
    pool_recycle=1800,
    echo=configured_settings.SQL_ECHO,
)


def _assert_no_duplicate_timeout_args(url: str | URL) -> None:
    """Reject URL query timeouts that would collide with worker connect_args."""

    duplicates = set(make_url(url).query).intersection(_PYMYSQL_TIMEOUT_KEYS)
    if duplicates:
        raise ValueError(
            "DATABASE_URL must not specify "
            + ", ".join(sorted(duplicates))
            + " when worker connect_args configure PyMySQL timeouts"
        )


def _worker_connect_args(settings: Settings, url: str | URL) -> dict[str, float]:
    """Build numeric PyMySQL timeout kwargs without colliding with URL query args."""

    _assert_no_duplicate_timeout_args(url)
    return {
        "connect_timeout": settings.WORKER_DB_CONNECT_TIMEOUT_SECONDS,
        "read_timeout": settings.WORKER_DB_READ_TIMEOUT_SECONDS,
        "write_timeout": settings.WORKER_DB_WRITE_TIMEOUT_SECONDS,
    }


def _heartbeat_connect_args(settings: Settings, url: str | URL) -> dict[str, float]:
    """Build numeric PyMySQL timeout kwargs for the isolated heartbeat engine."""

    _assert_no_duplicate_timeout_args(url)
    return {
        "connect_timeout": settings.WORKER_HEARTBEAT_CONNECT_TIMEOUT_SECONDS,
        "read_timeout": settings.WORKER_HEARTBEAT_READ_TIMEOUT_SECONDS,
        "write_timeout": settings.WORKER_HEARTBEAT_WRITE_TIMEOUT_SECONDS,
    }


def create_worker_engine(
    settings: Settings | None = None,
    *,
    url: str | URL | None = None,
) -> Engine:
    """Create the worker-owned engine for recovery, claim, handlers, and persistence."""

    app_settings = configured_settings if settings is None else settings
    database_url = app_settings.DATABASE_URL if url is None else url
    return create_configured_engine(
        database_url,
        pool_pre_ping=True,
        pool_recycle=1800,
        echo=app_settings.SQL_ECHO,
        pool_size=app_settings.WORKER_DB_POOL_SIZE,
        max_overflow=app_settings.WORKER_DB_MAX_OVERFLOW,
        pool_timeout=app_settings.WORKER_DB_POOL_TIMEOUT_SECONDS,
        connect_args=_worker_connect_args(app_settings, database_url),
    )


def create_heartbeat_engine(
    settings: Settings | None = None,
    *,
    url: str | URL | None = None,
) -> Engine:
    """Create the isolated heartbeat engine with tight driver I/O timeouts.

    PyMySQL socket timeouts bound individual socket operations, not overall
    thread execution or end-to-end shutdown deadlines.
    """

    app_settings = configured_settings if settings is None else settings
    database_url = app_settings.DATABASE_URL if url is None else url
    return create_configured_engine(
        database_url,
        pool_pre_ping=True,
        pool_recycle=1800,
        echo=app_settings.SQL_ECHO,
        pool_size=app_settings.WORKER_HEARTBEAT_POOL_SIZE,
        max_overflow=app_settings.WORKER_HEARTBEAT_MAX_OVERFLOW,
        pool_timeout=app_settings.WORKER_HEARTBEAT_POOL_TIMEOUT_SECONDS,
        connect_args=_heartbeat_connect_args(app_settings, database_url),
    )


__all__ = [
    "MYSQL_UTC_TIME_ZONE",
    "create_configured_engine",
    "create_heartbeat_engine",
    "create_worker_engine",
    "engine",
    "register_mysql_utc",
    "set_mysql_session_utc",
]
