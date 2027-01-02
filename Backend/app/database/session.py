from collections.abc import Generator

from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.config import settings as configured_settings
from app.database.connection import (
    create_heartbeat_engine,
    create_worker_engine,
    engine,
)

SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
)


def get_db() -> Generator[Session, None, None]:
    """Provide a database session per request and always close it."""
    db: Session = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def create_worker_session_factory(
    worker_engine: Engine | None = None,
    *,
    settings: Settings | None = None,
) -> sessionmaker[Session]:
    """Build a worker session factory bound to an explicit or new worker engine."""

    bind = (
        worker_engine
        if worker_engine is not None
        else create_worker_engine(configured_settings if settings is None else settings)
    )
    return sessionmaker(
        bind=bind,
        autoflush=False,
        autocommit=False,
    )


def create_heartbeat_session_factory(
    heartbeat_engine: Engine | None = None,
    *,
    settings: Settings | None = None,
) -> sessionmaker[Session]:
    """Build a heartbeat session factory bound to an explicit or new heartbeat engine."""

    bind = (
        heartbeat_engine
        if heartbeat_engine is not None
        else create_heartbeat_engine(
            configured_settings if settings is None else settings
        )
    )
    return sessionmaker(
        bind=bind,
        autoflush=False,
        autocommit=False,
    )


__all__ = [
    "SessionLocal",
    "create_heartbeat_session_factory",
    "create_worker_session_factory",
    "get_db",
]
