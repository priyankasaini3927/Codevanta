"""Opt-in real MySQL integration tests for executable job discovery.

These tests never fall back to the application database. They run only when
``CODEVANTA_TEST_MYSQL_URL`` names an explicitly isolated
``codevanta_enqueue_test_*`` scratch database (validated by
``tests.mysql_test_support``). The URL is never printed.

They verify discovery query behavior, UTC session semantics, and row visibility
against real MySQL without modifying production code.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event, func, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.job_lifecycle import (
    JOB_KIND_MARKER,
    JOB_STATUS_CANCELLED,
    JOB_STATUS_COMPLETED,
    JOB_STATUS_EXHAUSTED,
    JOB_STATUS_FAILED,
    JOB_STATUS_RUNNING,
    JOB_STATUS_SUCCEEDED,
    MARKER_JOB_TYPE_GITHUB_INSTALLATION_CLAIM,
    MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY,
    MAX_ATTEMPTS,
)
from app.models.job import Job
from app.worker.discovery import discover_executable_jobs
from tests.mysql_test_support import (
    create_scratch_engine,
    mysql_scratch_url,
    reset_scratch_database,
)

REPO_ID = "22222222-2222-4222-8222-222222222222"
DISCOVERY_DB_PREFIX = "codevanta_enqueue_test_"


@pytest.fixture
def mysql_engine():
    url = mysql_scratch_url(allowed_prefixes=(DISCOVERY_DB_PREFIX,))
    engine = create_scratch_engine(
        url,
        pool_size=2,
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


def _session_factory(engine, *, autoflush: bool = False) -> sessionmaker[Session]:
    return sessionmaker(
        bind=engine,
        autoflush=autoflush,
        autocommit=False,
        expire_on_commit=False,
    )


def _utc_now_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _count_jobs(session: Session) -> int:
    return int(session.scalar(select(func.count()).select_from(Job)) or 0)


def _ids(rows) -> list[str]:
    return [row.id for row in rows]


def _assert_mysql_utc_session(session: Session) -> None:
    time_zone, now, utc_now = session.execute(
        text("SELECT @@session.time_zone, NOW(), UTC_TIMESTAMP()")
    ).one()
    assert str(time_zone) == "+00:00"
    assert abs((now - utc_now).total_seconds()) <= 5


def _make_job(
    *,
    job_id: str,
    job_type: str = "repo_snapshot_sync",
    status: str = "queued",
    available_at: datetime,
    attempts: int = 0,
    max_attempts: int = 3,
    job_kind: str = "executable",
    idempotency_key: str | None = None,
) -> Job:
    payload = (
        {"repository_id": REPO_ID}
        if job_type == "repo_snapshot_sync"
        else {"repository_id": REPO_ID, "commit_sha": "a" * 40}
    )
    return Job(
        id=job_id,
        job_kind=job_kind,
        job_type=job_type,
        payload=payload,
        status=status,
        attempts=attempts,
        max_attempts=max_attempts,
        available_at=available_at,
        idempotency_key=idempotency_key or f"disc-mysql-{job_id}",
    )


def _make_marker_job(
    *,
    job_id: str,
    job_type: str = MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY,
    available_at: datetime,
    attempts: int = 0,
    max_attempts: int = 3,
    idempotency_key: str | None = None,
) -> Job:
    return Job(
        id=job_id,
        job_kind=JOB_KIND_MARKER,
        job_type=job_type,
        payload={},
        status=JOB_STATUS_COMPLETED,
        attempts=attempts,
        max_attempts=max_attempts,
        available_at=available_at,
        idempotency_key=idempotency_key or f"marker-mysql-{job_id}",
    )


def test_discover_mysql_returns_eligible_jobs_in_deterministic_order(
    mysql_engine,
) -> None:
    now = datetime(2026, 1, 1, 0, 1, 0)
    with _session_factory(mysql_engine)() as session:
        _assert_mysql_utc_session(session)
        session.add_all(
            [
                _make_job(
                    job_id="10000000-0000-4000-8000-000000000004",
                    available_at=datetime(2026, 1, 1, 0, 0, 5),
                ),
                _make_job(
                    job_id="10000000-0000-4000-8000-000000000003",
                    available_at=datetime(2026, 1, 1, 0, 0, 5),
                ),
                _make_job(
                    job_id="10000000-0000-4000-8000-000000000002",
                    available_at=datetime(2026, 1, 1, 0, 0, 1),
                ),
                _make_job(
                    job_id="10000000-0000-4000-8000-000000000001",
                    available_at=datetime(2026, 1, 1, 0, 0, 1),
                ),
            ]
        )
        session.commit()

    with _session_factory(mysql_engine)() as session:
        result = discover_executable_jobs(session, now=now)

    assert _ids(result) == [
        "10000000-0000-4000-8000-000000000001",
        "10000000-0000-4000-8000-000000000002",
        "10000000-0000-4000-8000-000000000003",
        "10000000-0000-4000-8000-000000000004",
    ]
    first = result[0]
    assert first.job_type == "repo_snapshot_sync"
    assert first.available_at == datetime(2026, 1, 1, 0, 0, 1)
    assert first.attempts == 0
    assert first.max_attempts == 3


def test_discover_mysql_applies_predicates_equality_boundary_and_job_type_filter(
    mysql_engine,
) -> None:
    now = datetime(2026, 1, 1, 12, 0, 0)
    with _session_factory(mysql_engine)() as session:
        session.add_all(
            [
                _make_job(
                    job_id="20000000-0000-4000-8000-000000000001",
                    job_type="analysis_run",
                    available_at=datetime(2026, 1, 1, 11, 59, 59),
                ),
                _make_job(
                    job_id="20000000-0000-4000-8000-000000000002",
                    job_type="repo_snapshot_sync",
                    available_at=now,  # equality boundary: eligible
                ),
                _make_job(
                    job_id="20000000-0000-4000-8000-000000000003",
                    job_type="repo_snapshot_sync",
                    available_at=datetime(2026, 1, 1, 12, 0, 1),  # future
                ),
                _make_job(
                    job_id="20000000-0000-4000-8000-000000000004",
                    job_type="repo_snapshot_sync",
                    status=JOB_STATUS_RUNNING,
                    available_at=now,
                ),
                _make_job(
                    job_id="20000000-0000-4000-8000-000000000005",
                    job_type="repo_snapshot_sync",
                    status=JOB_STATUS_SUCCEEDED,
                    available_at=now,
                ),
                _make_job(
                    job_id="20000000-0000-4000-8000-000000000006",
                    job_type="repo_snapshot_sync",
                    status=JOB_STATUS_FAILED,
                    available_at=now,
                ),
                _make_job(
                    job_id="20000000-0000-4000-8000-000000000007",
                    job_type="repo_snapshot_sync",
                    status=JOB_STATUS_CANCELLED,
                    available_at=now,
                ),
                _make_job(
                    job_id="20000000-0000-4000-8000-000000000008",
                    job_type="repo_snapshot_sync",
                    status=JOB_STATUS_EXHAUSTED,
                    available_at=now,
                ),
                _make_job(
                    job_id="20000000-0000-4000-8000-000000000009",
                    job_type="repo_snapshot_sync",
                    status="queued",
                    available_at=now,
                    attempts=3,
                    max_attempts=3,  # exhausted budget
                ),
                _make_job(
                    job_id="20000000-0000-4000-8000-000000000010",
                    job_type="analysis_run",
                    available_at=now,
                    attempts=MAX_ATTEMPTS - 1,
                    max_attempts=MAX_ATTEMPTS,
                ),
                _make_marker_job(
                    job_id="20000000-0000-4000-8000-000000000011",
                    job_type=MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY,
                    available_at=now,
                    idempotency_key="github-webhook:delivery-mysql",
                ),
                _make_marker_job(
                    job_id="20000000-0000-4000-8000-000000000012",
                    job_type=MARKER_JOB_TYPE_GITHUB_INSTALLATION_CLAIM,
                    available_at=now,
                    idempotency_key="github-installation-claim:99",
                ),
            ]
        )
        session.commit()

    with _session_factory(mysql_engine)() as session:
        all_types = discover_executable_jobs(session, now=now)
        only_repo = discover_executable_jobs(
            session, now=now, job_type="repo_snapshot_sync"
        )
        only_analysis = discover_executable_jobs(
            session, now=now, job_type="analysis_run"
        )

    assert _ids(all_types) == [
        "20000000-0000-4000-8000-000000000001",
        "20000000-0000-4000-8000-000000000002",
        "20000000-0000-4000-8000-000000000010",
    ]
    assert _ids(only_repo) == ["20000000-0000-4000-8000-000000000002"]
    assert _ids(only_analysis) == [
        "20000000-0000-4000-8000-000000000001",
        "20000000-0000-4000-8000-000000000010",
    ]


def test_discover_mysql_respects_default_and_explicit_limits(mysql_engine) -> None:
    now = datetime(2026, 1, 1, 0, 1, 0)
    with _session_factory(mysql_engine)() as session:
        for i in range(12):
            session.add(
                _make_job(
                    job_id=f"30000000-0000-4000-8000-{i:012d}",
                    available_at=datetime(2026, 1, 1, 0, 0, i),
                    idempotency_key=f"limit-{i}",
                )
            )
        session.commit()

    with _session_factory(mysql_engine)() as session:
        default_result = discover_executable_jobs(session, now=now)
        limited_result = discover_executable_jobs(session, now=now, limit=2)

    assert _ids(default_result) == [
        f"30000000-0000-4000-8000-{i:012d}" for i in range(10)
    ]
    assert _ids(limited_result) == [
        "30000000-0000-4000-8000-000000000000",
        "30000000-0000-4000-8000-000000000001",
    ]


def test_discover_mysql_is_read_only_and_does_not_emit_writes(mysql_engine) -> None:
    now = datetime(2026, 1, 1, 0, 0, 0)
    with _session_factory(mysql_engine)() as session:
        session.add(
            _make_job(
                job_id="40000000-0000-4000-8000-000000000001",
                job_type="repo_snapshot_sync",
                available_at=now,
                attempts=1,
                max_attempts=3,
            )
        )
        session.commit()

    statements: list[str] = []

    def before_cursor_execute(
        _conn, _cursor, statement, _parameters, _context, _executemany
    ):
        statements.append(str(statement).lstrip().upper())

    event.listen(mysql_engine, "before_cursor_execute", before_cursor_execute)
    try:
        with _session_factory(mysql_engine)() as session:
            before = session.execute(
                select(
                    Job.status,
                    Job.attempts,
                    Job.max_attempts,
                    Job.available_at,
                    Job.lease_token,
                    Job.lease_expires_at,
                    Job.locked_at,
                    Job.locked_by,
                    Job.started_at,
                    Job.completed_at,
                    Job.worker_heartbeat_at,
                    Job.last_error,
                    Job.error_code,
                ).where(Job.id == "40000000-0000-4000-8000-000000000001")
            ).one()

            called: list[str] = []
            original_commit = session.commit
            original_rollback = session.rollback
            original_flush = session.flush
            original_close = session.close
            session.commit = lambda: called.append("commit")  # type: ignore[method-assign]
            session.rollback = lambda: called.append("rollback")  # type: ignore[method-assign]
            session.flush = lambda *args, **kwargs: called.append("flush")  # type: ignore[method-assign]
            session.close = lambda: called.append("close")  # type: ignore[method-assign]
            try:
                result = discover_executable_jobs(
                    session, now=now, job_type="repo_snapshot_sync"
                )
            finally:
                session.close = original_close  # type: ignore[method-assign]
                session.commit = original_commit  # type: ignore[method-assign]
                session.rollback = original_rollback  # type: ignore[method-assign]
                session.flush = original_flush  # type: ignore[method-assign]

            assert _ids(result) == ["40000000-0000-4000-8000-000000000001"]
            assert called == []

            after = session.execute(
                select(
                    Job.status,
                    Job.attempts,
                    Job.max_attempts,
                    Job.available_at,
                    Job.lease_token,
                    Job.lease_expires_at,
                    Job.locked_at,
                    Job.locked_by,
                    Job.started_at,
                    Job.completed_at,
                    Job.worker_heartbeat_at,
                    Job.last_error,
                    Job.error_code,
                ).where(Job.id == "40000000-0000-4000-8000-000000000001")
            ).one()
            assert after == before
            assert _count_jobs(session) == 1
    finally:
        event.remove(mysql_engine, "before_cursor_execute", before_cursor_execute)

    # Explicit allowlist: read-only discovery may emit SELECT and transaction
    # control statements only. Any write/DDL/SET/SHOW/LOCK/SAVEPOINT statement fails.
    allowed_prefixes = ("SELECT", "ROLLBACK", "COMMIT", "BEGIN", "START TRANSACTION")
    assert any(stmt.startswith("SELECT") for stmt in statements), statements
    unexpected = [stmt for stmt in statements if not stmt.startswith(allowed_prefixes)]
    assert not unexpected, unexpected


def test_discover_mysql_uses_utc_session_now_boundary(mysql_engine) -> None:
    """Real MySQL UTC session semantics: due rows (including exact now boundary) are eligible.

    Job.available_at is a naive MySQL DATETIME with second precision (no fractional
    seconds). The boundary uses a second-precision value so equality is exact after
    MySQL storage/round-trip.
    """
    with _session_factory(mysql_engine)() as session:
        _assert_mysql_utc_session(session)
        now = _utc_now_naive().replace(microsecond=0)
        session.add_all(
            [
                _make_job(
                    job_id="50000000-0000-4000-8000-000000000001",
                    available_at=now - timedelta(seconds=5),
                ),
                _make_job(
                    job_id="50000000-0000-4000-8000-000000000002",
                    available_at=now,
                ),
                _make_job(
                    job_id="50000000-0000-4000-8000-000000000003",
                    available_at=now + timedelta(seconds=30),
                ),
            ]
        )
        session.commit()

        stored_boundary = session.scalar(
            select(Job.available_at).where(
                Job.id == "50000000-0000-4000-8000-000000000002"
            )
        )
        assert stored_boundary == now

    with _session_factory(mysql_engine)() as session:
        _assert_mysql_utc_session(session)
        result = discover_executable_jobs(session, now=now)

    assert _ids(result) == [
        "50000000-0000-4000-8000-000000000001",
        "50000000-0000-4000-8000-000000000002",
    ]
