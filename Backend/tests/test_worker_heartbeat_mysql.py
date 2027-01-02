"""Opt-in real MySQL integration tests for executable lease heartbeats.

These tests exercise ``heartbeat_executable_job`` against an isolated
``codevanta_enqueue_test_*`` scratch database. They never fall back to the
application database, never print the configured URL, and skip when
``CODEVANTA_TEST_MYSQL_URL`` is not set.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta

import pytest
from sqlalchemy import event, select, text, update
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.job_lifecycle import JOB_KIND_EXECUTABLE, JOB_STATUS_RUNNING
from app.database.connection import (
    MYSQL_UTC_TIME_ZONE,
    create_heartbeat_engine,
    create_worker_engine,
    set_mysql_session_utc,
)
from app.database.session import (
    create_heartbeat_session_factory,
    create_worker_session_factory,
)
from app.models.job import Job
from app.worker.errors import LeaseLostError
from app.worker.heartbeat_service import heartbeat_executable_job
from app.worker.lease import ValidatedHeartbeatRequest, validate_heartbeat_request
from tests.mysql_test_support import (
    create_scratch_engine,
    mysql_scratch_url,
    reset_scratch_database,
)

HEARTBEAT_DB_PREFIX = "codevanta_enqueue_test_"
NOW = datetime(2026, 1, 1, 12, 0, 0)
LEASE_SECONDS = 300
NEW_EXPIRY = NOW + timedelta(seconds=LEASE_SECONDS)
REPO_ID = "22222222-2222-4222-8222-222222222222"
COMMIT_SHA = "a" * 40
LEASE_TOKEN = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
UPPERCASE_TOKEN = LEASE_TOKEN.upper()
NEWER_TOKEN = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
NEWER_EXPIRY = NOW + timedelta(seconds=600)
LEGACY_LOCKED_AT = datetime(2026, 1, 1, 11, 0, 0)
LEGACY_LOCKED_BY = "legacy-marker-owner"
TASK_TIMEOUT_SECONDS = 30


@pytest.fixture
def mysql_engine():
    url = mysql_scratch_url(allowed_prefixes=(HEARTBEAT_DB_PREFIX,))
    engine = create_scratch_engine(
        url,
        pool_size=3,
        max_overflow=0,
        pool_pre_ping=True,
        pool_recycle=1800,
    )
    try:
        reset_scratch_database(engine)
        Job.__table__.create(engine)
        yield engine
    finally:
        engine.dispose()


def _session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )


def _request(
    *,
    job_id: str,
    lease_token: str = LEASE_TOKEN,
    now: datetime = NOW,
    lease_seconds: int = LEASE_SECONDS,
) -> ValidatedHeartbeatRequest:
    return validate_heartbeat_request(
        job_id=job_id,
        job_type="repo_snapshot_sync",
        lease_token=lease_token,
        now=now,
        lease_seconds=lease_seconds,
    )


def _make_job(
    *,
    job_id: str,
    lease_token: str = LEASE_TOKEN,
    lease_expires_at: datetime = NEW_EXPIRY,
) -> Job:
    return Job(
        id=job_id,
        job_kind=JOB_KIND_EXECUTABLE,
        job_type="repo_snapshot_sync",
        payload={"repository_id": REPO_ID},
        status=JOB_STATUS_RUNNING,
        attempts=1,
        max_attempts=3,
        available_at=NOW,
        lease_token=lease_token,
        lease_expires_at=lease_expires_at,
        started_at=NOW,
        locked_at=LEGACY_LOCKED_AT,
        locked_by=LEGACY_LOCKED_BY,
        idempotency_key=f"heartbeat-mysql-{job_id}",
    )


def _seed_job(engine: Engine, job: Job) -> None:
    with _session_factory(engine)() as session:
        session.add(job)
        session.commit()


def _row_state(executor: Session | Connection, job_id: str) -> dict[str, object] | None:
    table = Job.__table__
    row = executor.execute(
        select(
            table.c.id,
            table.c.job_kind,
            table.c.job_type,
            table.c.status,
            table.c.attempts,
            table.c.max_attempts,
            table.c.lease_token,
            table.c.lease_expires_at,
            table.c.started_at,
            table.c.worker_heartbeat_at,
            table.c.locked_at,
            table.c.locked_by,
        ).where(table.c.id == job_id)
    ).one_or_none()
    return dict(row._mapping) if row is not None else None


def _fresh_row_state(engine: Engine, job_id: str) -> dict[str, object] | None:
    with engine.connect() as connection:
        state = _row_state(connection, job_id)
        connection.rollback()
    return state


def _assert_utc_second_precision(value: datetime) -> None:
    assert value.tzinfo is None
    assert value.microsecond == 0


@contextmanager
def _change_owner_before_heartbeat_update(
    engine: Engine,
    *,
    job_id: str,
    new_token: str,
    new_expiry: datetime,
) -> Iterator[None]:
    """Commit a newer owner while a heartbeat UPDATE is being issued.

    The event listener blocks the heartbeat's driver just before its UPDATE.
    A separate thread then commits the ownership change, so the heartbeat's
    conditional UPDATE must observe the newer token under MySQL's current-read
    semantics.
    """
    triggered = threading.Event()
    completed = threading.Event()
    errors: list[BaseException] = []
    local = threading.local()

    def before_cursor_execute(
        _connection,
        _cursor,
        statement,
        _parameters,
        _context,
        _executemany,
    ) -> None:
        sql = str(statement).lstrip().upper()
        if (
            sql.startswith("UPDATE JOBS")
            and "WORKER_HEARTBEAT_AT" in sql
            and not getattr(local, "seen", False)
        ):
            local.seen = True
            triggered.set()
            if not completed.wait(timeout=TASK_TIMEOUT_SECONDS):
                errors.append(TimeoutError("owner change did not complete"))

    def change_owner() -> None:
        if not triggered.wait(timeout=TASK_TIMEOUT_SECONDS):
            errors.append(TimeoutError("heartbeat UPDATE was not observed"))
            return
        try:
            with _session_factory(engine)() as session:
                session.execute(
                    update(Job.__table__)
                    .where(Job.__table__.c.id == job_id)
                    .values(lease_token=new_token, lease_expires_at=new_expiry)
                )
                session.commit()
        except Exception as exc:  # noqa: BLE001 - worker thread must terminate cleanly
            errors.append(exc)
        finally:
            completed.set()

    event.listen(engine, "before_cursor_execute", before_cursor_execute)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(change_owner)
            try:
                yield
            finally:
                future.result(timeout=TASK_TIMEOUT_SECONDS)
        if errors:
            raise errors[0]
    finally:
        event.remove(engine, "before_cursor_execute", before_cursor_execute)


def test_heartbeat_mysql_renews_live_lease(mysql_engine: Engine) -> None:
    job_id = "10000000-0000-4000-8000-000000000001"
    _seed_job(mysql_engine, _make_job(job_id=job_id))
    before = _fresh_row_state(mysql_engine, job_id)
    assert before is not None

    with _session_factory(mysql_engine)() as session:
        result = heartbeat_executable_job(session, _request(job_id=job_id))
        in_transaction = _row_state(session, job_id)
        assert in_transaction is not None
        assert in_transaction["lease_expires_at"] == NEW_EXPIRY
        assert in_transaction["worker_heartbeat_at"] == NOW
        session.commit()

    assert result == NEW_EXPIRY
    after = _fresh_row_state(mysql_engine, job_id)
    assert after is not None
    _assert_utc_second_precision(result)
    _assert_utc_second_precision(after["lease_expires_at"])  # type: ignore[arg-type]
    _assert_utc_second_precision(after["worker_heartbeat_at"])  # type: ignore[arg-type]

    assert after["lease_expires_at"] == NEW_EXPIRY
    assert after["worker_heartbeat_at"] == NOW
    for field in (
        "id",
        "job_kind",
        "job_type",
        "status",
        "attempts",
        "max_attempts",
        "lease_token",
        "started_at",
        "locked_at",
        "locked_by",
    ):
        assert after[field] == before[field], field


def test_heartbeat_mysql_exact_token_comparison_rejects_case_variant(
    mysql_engine: Engine,
) -> None:
    job_id = "10000000-0000-4000-8000-000000000002"
    _seed_job(
        mysql_engine,
        _make_job(job_id=job_id, lease_token=UPPERCASE_TOKEN),
    )
    before = _fresh_row_state(mysql_engine, job_id)

    with _session_factory(mysql_engine)() as session:
        with pytest.raises(LeaseLostError):
            heartbeat_executable_job(session, _request(job_id=job_id))
        session.rollback()

    after = _fresh_row_state(mysql_engine, job_id)
    assert before is not None and after is not None
    assert after["lease_token"] == UPPERCASE_TOKEN
    assert after["lease_expires_at"] == NEW_EXPIRY
    assert after["worker_heartbeat_at"] is None


def test_heartbeat_mysql_stale_worker_loses_to_concurrent_owner_change(
    mysql_engine: Engine,
) -> None:
    job_id = "10000000-0000-4000-8000-000000000003"
    _seed_job(mysql_engine, _make_job(job_id=job_id))

    with (
        _change_owner_before_heartbeat_update(
            mysql_engine,
            job_id=job_id,
            new_token=NEWER_TOKEN,
            new_expiry=NEWER_EXPIRY,
        ),
        _session_factory(mysql_engine)() as session,
    ):
        with pytest.raises(LeaseLostError):
            heartbeat_executable_job(session, _request(job_id=job_id))
        session.rollback()

    after = _fresh_row_state(mysql_engine, job_id)
    assert after is not None
    assert after["lease_token"] == NEWER_TOKEN
    assert after["lease_expires_at"] == NEWER_EXPIRY
    assert after["worker_heartbeat_at"] is None


def test_isolated_worker_and_heartbeat_engines_use_utc_on_mysql() -> None:
    """Opt-in MySQL coverage for UTC listener and heartbeat-engine isolation."""
    url = mysql_scratch_url(allowed_prefixes=(HEARTBEAT_DB_PREFIX,))
    settings = Settings(DATABASE_URL=url)
    worker_engine = create_worker_engine(settings, url=url)
    heartbeat_engine = create_heartbeat_engine(settings, url=url)
    try:
        assert event.contains(worker_engine, "connect", set_mysql_session_utc)
        assert event.contains(heartbeat_engine, "connect", set_mysql_session_utc)
        for engine in (worker_engine, heartbeat_engine):
            with engine.connect() as connection:
                assert (
                    connection.execute(text("SELECT @@session.time_zone")).scalar()
                    == MYSQL_UTC_TIME_ZONE
                )

        reset_scratch_database(worker_engine)
        Job.__table__.create(worker_engine)
        job_id = "10000000-0000-4000-8000-000000000099"
        with create_worker_session_factory(worker_engine)() as session, session.begin():
            session.add(
                _make_job(job_id=job_id, lease_expires_at=NOW + timedelta(seconds=60))
            )
        with create_heartbeat_session_factory(heartbeat_engine)() as session, session.begin():
            assert heartbeat_executable_job(session, _request(job_id=job_id)) == NEW_EXPIRY
        state = _fresh_row_state(worker_engine, job_id)
        assert state is not None
        assert state["lease_expires_at"] == NEW_EXPIRY
    finally:
        worker_engine.dispose()
        heartbeat_engine.dispose()
