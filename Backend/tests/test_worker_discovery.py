"""Focused tests for empty-queue behavior in executable job discovery."""

from __future__ import annotations

from datetime import datetime

import pytest
from app.models.job import Job
from app.worker.discovery import discover_executable_jobs
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

REPO_ID = "22222222-2222-4222-8222-222222222222"


@pytest.fixture
def engine():
    db_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Job.__table__.create(db_engine)
    try:
        yield db_engine
    finally:
        db_engine.dispose()


@pytest.fixture
def db(engine) -> Session:
    session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()
    try:
        yield session
    finally:
        session.close()


def _count_jobs(session: Session) -> int:
    return int(session.scalar(select(func.count()).select_from(Job)) or 0)


def _make_non_eligible_future_job() -> Job:
    return Job(
        id="11111111-1111-4111-8111-111111111111",
        job_kind="executable",
        job_type="repo_snapshot_sync",
        payload={"repository_id": REPO_ID},
        status="queued",
        attempts=0,
        max_attempts=3,
        available_at=datetime(2026, 1, 2, 0, 0, 0),
        idempotency_key="discovery-empty-1",
    )


def test_discover_executable_jobs_returns_empty_list_when_no_jobs_exist(
    db: Session,
) -> None:
    result = discover_executable_jobs(db, now=datetime(2026, 1, 1, 0, 0, 0))

    assert result == []
    assert isinstance(result, list)
    assert result is not None


def test_discover_executable_jobs_returns_empty_list_with_job_type_filter(
    db: Session,
) -> None:
    result = discover_executable_jobs(
        db,
        now=datetime(2026, 1, 1, 0, 0, 0),
        job_type="repo_snapshot_sync",
    )

    assert result == []
    assert isinstance(result, list)
    assert result is not None


def test_discover_executable_jobs_empty_result_is_read_only(db: Session) -> None:
    called: list[str] = []
    original_commit = db.commit
    original_rollback = db.rollback
    original_flush = db.flush
    original_close = db.close
    db.commit = lambda: called.append("commit")  # type: ignore[method-assign]
    db.rollback = lambda: called.append("rollback")  # type: ignore[method-assign]
    db.flush = lambda *args, **kwargs: called.append("flush")  # type: ignore[method-assign]
    db.close = lambda: called.append("close")  # type: ignore[method-assign]
    try:
        result = discover_executable_jobs(db, now=datetime(2026, 1, 1, 0, 0, 0))
    finally:
        db.close = original_close  # type: ignore[method-assign]
        db.commit = original_commit  # type: ignore[method-assign]
        db.rollback = original_rollback  # type: ignore[method-assign]
        db.flush = original_flush  # type: ignore[method-assign]

    assert result == []
    assert isinstance(result, list)
    assert called == []


def test_discover_executable_jobs_empty_result_does_not_change_job_state(
    db: Session,
) -> None:
    job = _make_non_eligible_future_job()
    db.add(job)
    db.commit()

    assert _count_jobs(db) == 1

    result = discover_executable_jobs(
        db,
        now=datetime(2026, 1, 1, 0, 0, 0),
        job_type="repo_snapshot_sync",
    )

    assert result == []
    assert isinstance(result, list)

    db.expire_all()
    persisted = db.get(Job, "11111111-1111-4111-8111-111111111111")
    assert persisted is not None
    assert persisted.job_kind == "executable"
    assert persisted.job_type == "repo_snapshot_sync"
    assert persisted.status == "queued"
    assert persisted.attempts == 0
    assert persisted.max_attempts == 3
    assert persisted.available_at == datetime(2026, 1, 2, 0, 0, 0)
    assert persisted.lease_token is None
    assert persisted.lease_expires_at is None
    assert persisted.locked_at is None
    assert persisted.locked_by is None
    assert persisted.started_at is None
    assert persisted.completed_at is None
    assert persisted.worker_heartbeat_at is None
    assert persisted.last_error is None
    assert persisted.error_code is None
