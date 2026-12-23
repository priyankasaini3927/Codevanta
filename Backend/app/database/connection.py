from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine

from app.core.config import settings

# All persisted datetimes are naive UTC. Model defaults use ``func.now()``, so
# MySQL must evaluate that function in UTC too; otherwise application-written
# ``available_at``/lease timestamps and DB-written ``created_at``/``updated_at``
# differ by the server's local offset (IST on the current host).
MYSQL_UTC_TIME_ZONE = "+00:00"
_MYSQL_UTC_SESSION_STATEMENT = f"SET time_zone = '{MYSQL_UTC_TIME_ZONE}'"
_MYSQL_DIALECTS = frozenset({"mysql", "mariadb"})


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
    settings.DATABASE_URL,
    pool_pre_ping=True,
    pool_recycle=1800,
    echo=settings.SQL_ECHO,
)
