"""Opt-in real MySQL integration tests for atomic executable job claiming.

These tests exercise ``claim_executable_jobs`` against an isolated
``codevanta_enqueue_test_*`` scratch database. They never fall back to the
application database, never print the configured URL, and skip when
``CODEVANTA_TEST_MYSQL_URL`` is not set.

All compared datetimes are naive UTC with microsecond=0 because MySQL DATETIME
has second precision. Persisted state is read with Core SELECT so stale ORM
identity-map entries cannot mask the claim UPDATE.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import event, select, text, update
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session, sessionmaker

from app.core.job_lifecycle import (
    JOB_KIND_EXECUTABLE,
    JOB_STATUS_CANCELLED,
    JOB_STATUS_EXHAUSTED,
    JOB_STATUS_FAILED,
    JOB_STATUS_QUEUED,
    JOB_STATUS_RUNNING,
    JOB_STATUS_SUCCEEDED,
)
from app.models.job import Job
from app.worker.claim import ValidatedClaimRequest, validate_claim_request
from app.worker.claim_service import claim_executable_jobs
from app.worker.contracts import ClaimedJob
from app.worker.discovery import DEFAULT_DISCOVERY_LIMIT, discover_executable_jobs
from tests.mysql_test_support import (
    create_scratch_engine,
    mysql_scratch_url,
    reset_scratch_database,
)

CLAIM_DB_PREFIX = "codevanta_enqueue_test_"
NOW = datetime(2026, 1, 1, 12, 0, 0)
LEASE_SECONDS = 300
WORKER_ID = "mysql-worker-01"
REPO_ID = "22222222-2222-4222-8222-222222222222"
USER_ID = "55555555-5555-4555-8555-555555555555"
COMMIT_SHA = "a" * 40
LEGACY_LOCKED_AT = datetime(2026, 1, 1, 11, 0, 0)
LEGACY_LOCKED_BY = "legacy-marker-owner"
BARRIER_TIMEOUT_SECONDS = 10
TASK_TIMEOUT_SECONDS = 30
LOCK_WAIT_TIMEOUT_SECONDS = 10
CONCURRENT_WORKER_IDS = ("mysql-worker-a", "mysql-worker-b")
WorkerResult = tuple[str, list[ClaimedJob], str | None, int | None]

IMMUTABLE_CLAIM_FIELDS = (
    "job_kind",
    "job_type",
    "payload",
    "available_at",
    "locked_at",
    "locked_by",
    "worker_heartbeat_at",
    "completed_at",
    "last_error",
    "error_code",
    "idempotency_key",
    "created_at",
)


@pytest.fixture
def mysql_engine():
    url = mysql_scratch_url(allowed_prefixes=(CLAIM_DB_PREFIX,))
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


def _request(
    *,
    now: datetime = NOW,
    worker_id: str = WORKER_ID,
    lease_seconds: int = LEASE_SECONDS,
    limit: int = DEFAULT_DISCOVERY_LIMIT,
    job_type: str | None = None,
) -> ValidatedClaimRequest:
    return validate_claim_request(
        now,
        worker_id=worker_id,
        lease_seconds=lease_seconds,
        limit=limit,
        job_type=job_type,
    )


def _payload_for(job_type: str) -> dict[str, str]:
    if job_type == "analysis_run":
        return {
            "repository_id": REPO_ID,
            "user_id": USER_ID,
            "commit_sha": COMMIT_SHA,
        }
    return {"repository_id": REPO_ID, "user_id": USER_ID}


def _make_job(
    *,
    job_id: str,
    job_type: str = "repo_snapshot_sync",
    status: str = JOB_STATUS_QUEUED,
    available_at: datetime = NOW,
    attempts: int = 0,
    max_attempts: int = 3,
    locked_at: datetime | None = None,
    locked_by: str | None = None,
    idempotency_key: str | None = None,
) -> Job:
    return Job(
        id=job_id,
        job_kind=JOB_KIND_EXECUTABLE,
        job_type=job_type,
        payload=_payload_for(job_type),
        status=status,
        attempts=attempts,
        max_attempts=max_attempts,
        available_at=available_at,
        locked_at=locked_at,
        locked_by=locked_by,
        idempotency_key=idempotency_key or f"claim-mysql-{job_id}",
    )


def _seed_jobs(engine, jobs: list[Job]) -> None:
    with _session_factory(engine)() as session:
        session.add_all(jobs)
        session.commit()


def _row_state(executor: Session | Connection, job_id: str) -> dict[str, object] | None:
    table = Job.__table__
    row = executor.execute(
        select(
            table.c.id,
            table.c.job_kind,
            table.c.job_type,
            table.c.payload,
            table.c.status,
            table.c.attempts,
            table.c.max_attempts,
            table.c.available_at,
            table.c.locked_at,
            table.c.locked_by,
            table.c.lease_token,
            table.c.lease_expires_at,
            table.c.started_at,
            table.c.worker_heartbeat_at,
            table.c.completed_at,
            table.c.last_error,
            table.c.error_code,
            table.c.idempotency_key,
            table.c.created_at,
            table.c.updated_at,
        ).where(table.c.id == job_id)
    ).one_or_none()
    return dict(row._mapping) if row is not None else None


def _fresh_row_state(engine, job_id: str) -> dict[str, object] | None:
    with engine.connect() as connection:
        state = _row_state(connection, job_id)
        connection.rollback()
    return state


def _claimed_ids(claimed: list[ClaimedJob]) -> list[str]:
    return [job.job_id for job in claimed]


def _assert_utc_second_precision(value: datetime) -> None:
    assert value.tzinfo is None
    assert value.microsecond == 0


def _assert_canonical_uuid4(value: str) -> None:
    parsed = UUID(value)
    assert str(parsed) == value
    assert parsed.version == 4


def _assert_repeatable_read(engine) -> None:
    with engine.connect() as connection:
        isolation = (
            str(connection.execute(text("SELECT @@transaction_isolation")).scalar_one())
            .strip()
            .upper()
        )
        connection.rollback()
    assert isolation == "REPEATABLE-READ"


def _assert_innodb_jobs_table(engine) -> None:
    with engine.connect() as connection:
        engine_name = connection.execute(
            text(
                "SELECT ENGINE FROM information_schema.tables "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'jobs'"
            )
        ).scalar_one_or_none()
        connection.rollback()
    if engine_name is None:
        pytest.fail("jobs table was not found in information_schema.tables")
    if str(engine_name) != "InnoDB":
        pytest.fail(
            f"jobs table must use the InnoDB storage engine, found {engine_name!r}"
        )


@contextmanager
def _barrier_after_discovery(engine, on_discovery):
    """Hold both claimers until each has completed the discovery SELECT.

    The barrier runs from ``after_cursor_execute``, before SQLAlchemy returns
    from discovery and therefore before either claimer can execute the
    conditional UPDATE.
    """
    local = threading.local()
    barrier = threading.Barrier(2, timeout=BARRIER_TIMEOUT_SECONDS)

    def after_cursor_execute(
        _connection,
        _cursor,
        statement,
        _parameters,
        _context,
        _executemany,
    ) -> None:
        if getattr(local, "seen", False):
            return
        sql = str(statement).lstrip().lower()
        if (
            sql.startswith("select")
            and "jobs" in sql
            and "available_at" in sql
            and "status" in sql
            and "attempts" in sql
        ):
            local.seen = True
            on_discovery()
            barrier.wait(timeout=BARRIER_TIMEOUT_SECONDS)

    event.listen(engine, "after_cursor_execute", after_cursor_execute)
    try:
        yield
    finally:
        event.remove(engine, "after_cursor_execute", after_cursor_execute)


def _claim_worker(
    engine,
    *,
    worker_id: str,
    index: int,
    results: dict[int, WorkerResult],
    results_lock: threading.Lock,
) -> None:
    session_factory = _session_factory(engine)
    with session_factory() as session:
        connection_id: int | None = None
        try:
            connection = session.connection()
            connection.execute(
                text(
                    f"SET SESSION innodb_lock_wait_timeout = "
                    f"{LOCK_WAIT_TIMEOUT_SECONDS}"
                )
            )
            connection_id = int(
                connection.execute(text("SELECT CONNECTION_ID()")).scalar_one()
            )
            dbapi_connection = connection.connection.dbapi_connection

            claim_session = session
            claimed = claim_executable_jobs(
                claim_session, _request(worker_id=worker_id)
            )
            assert session is claim_session

            after_connection = session.connection()
            assert after_connection.connection.dbapi_connection is dbapi_connection
            after_connection_id = int(
                after_connection.execute(text("SELECT CONNECTION_ID()")).scalar_one()
            )
            assert after_connection_id == connection_id

            session.commit()
            with results_lock:
                results[index] = ("ok", claimed, None, connection_id)
        except Exception as exc:  # noqa: BLE001 - every worker transaction must terminate
            session.rollback()
            with results_lock:
                results[index] = ("error", [], type(exc).__name__, connection_id)


def _run_concurrent_claims(
    engine, worker_ids: tuple[str, str]
) -> tuple[dict[int, WorkerResult], list[str], list[tuple[str, int]]]:
    _assert_innodb_jobs_table(engine)
    _assert_repeatable_read(engine)

    results: dict[int, WorkerResult] = {}
    results_lock = threading.Lock()
    events: list[str] = []
    updates: list[tuple[str, int]] = []
    events_lock = threading.Lock()

    def record(kind: str) -> None:
        with events_lock:
            events.append(kind)

    def before_cursor_execute(
        _connection,
        _cursor,
        statement,
        _parameters,
        _context,
        _executemany,
    ) -> None:
        if str(statement).lstrip().upper().startswith("UPDATE JOBS"):
            record("update")

    def after_cursor_execute(
        _connection,
        _cursor,
        statement,
        _parameters,
        _context,
        _executemany,
    ) -> None:
        sql = str(statement).lstrip().upper()
        if sql.startswith("UPDATE JOBS"):
            rowcount = int(_cursor.rowcount) if _cursor.rowcount is not None else -1
            with events_lock:
                updates.append((sql, rowcount))

    event.listen(engine, "before_cursor_execute", before_cursor_execute)
    event.listen(engine, "after_cursor_execute", after_cursor_execute)
    try:
        with (
            _barrier_after_discovery(engine, lambda: record("discovery")),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            futures = [
                pool.submit(
                    _claim_worker,
                    engine,
                    worker_id=worker_id,
                    index=index,
                    results=results,
                    results_lock=results_lock,
                )
                for index, worker_id in enumerate(worker_ids)
            ]
            for future in futures:
                future.result(timeout=TASK_TIMEOUT_SECONDS)
    finally:
        event.remove(engine, "after_cursor_execute", after_cursor_execute)
        event.remove(engine, "before_cursor_execute", before_cursor_execute)

    return results, events, updates


def _claim_once(
    engine, request: ValidatedClaimRequest | None = None
) -> list[ClaimedJob]:
    with _session_factory(engine)() as session:
        try:
            connection = session.connection()
            connection.execute(
                text(
                    f"SET SESSION innodb_lock_wait_timeout = "
                    f"{LOCK_WAIT_TIMEOUT_SECONDS}"
                )
            )
            active_request = request if request is not None else _request()
            claimed = claim_executable_jobs(session, active_request)
            session.commit()
            return claimed
        except Exception:
            session.rollback()
            raise


def _claim_after_external_cancel(
    engine, job_id: str
) -> tuple[list[ClaimedJob], list[str], list[tuple[str, int]], int | None, list[str]]:
    events: list[str] = []
    updates: list[tuple[str, int]] = []
    events_lock = threading.Lock()
    discovery_event = threading.Event()
    proceed_event = threading.Event()
    external_in_progress = threading.Event()
    discovery_seen = False
    external_committed = False
    external_rowcount: int | None = None
    discovered_ids: list[str] = []

    def record(kind: str) -> None:
        with events_lock:
            events.append(kind)

    def after_cursor_execute(
        _connection,
        _cursor,
        statement,
        _parameters,
        _context,
        _executemany,
    ) -> None:
        nonlocal discovery_seen
        if external_in_progress.is_set():
            return

        sql = str(statement).lstrip()
        sql_lower = sql.lower()
        if (
            not discovery_seen
            and sql_lower.startswith("select")
            and "jobs" in sql_lower
            and "available_at" in sql_lower
            and "status" in sql_lower
            and "attempts" in sql_lower
        ):
            discovery_seen = True
            record("discovery")
            discovery_event.set()
            if not proceed_event.wait(timeout=TASK_TIMEOUT_SECONDS):
                raise RuntimeError("timed out waiting for external cancellation")
            return

        if sql.upper().startswith("UPDATE JOBS"):
            rowcount = int(_cursor.rowcount) if _cursor.rowcount is not None else -1
            record("update")
            with events_lock:
                updates.append((sql.upper(), rowcount))

    event.listen(engine, "after_cursor_execute", after_cursor_execute)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(_claim_once, engine)
            try:
                if not discovery_event.wait(timeout=TASK_TIMEOUT_SECONDS):
                    raise AssertionError("claim discovery SELECT was not intercepted")

                external_in_progress.set()
                try:
                    with _session_factory(engine)() as external_session:
                        before = _row_state(external_session, job_id)
                        assert before is not None
                        assert before["status"] == JOB_STATUS_QUEUED
                        assert before["attempts"] == 0

                        discovered = discover_executable_jobs(
                            external_session, now=NOW, limit=1
                        )
                        discovered_ids = [job.id for job in discovered]

                        result = external_session.execute(
                            update(Job.__table__)
                            .where(
                                Job.__table__.c.id == job_id,
                                Job.__table__.c.status == JOB_STATUS_QUEUED,
                            )
                            .values(status=JOB_STATUS_CANCELLED)
                        )
                        external_rowcount = int(result.rowcount)
                        record("external_update")
                        if external_rowcount != 1:
                            raise AssertionError(
                                "external cancellation did not update exactly one row"
                            )
                        external_session.commit()
                    external_committed = True
                finally:
                    external_in_progress.clear()
                    record(
                        "external_commit" if external_committed else "external_rollback"
                    )
                    proceed_event.set()

                claimed = future.result(timeout=TASK_TIMEOUT_SECONDS)
            finally:
                proceed_event.set()
    finally:
        event.remove(engine, "after_cursor_execute", after_cursor_execute)

    return claimed, events, updates, external_rowcount, discovered_ids


def _claim_batch_after_first_cancelled(
    engine, limit: int
) -> tuple[list[ClaimedJob], list[str], list[tuple[str, int]], int | None, list[str]]:
    events: list[str] = []
    updates: list[tuple[str, int]] = []
    events_lock = threading.Lock()
    discovery_event = threading.Event()
    proceed_event = threading.Event()
    external_in_progress = threading.Event()
    discovery_seen = False
    external_committed = False
    external_rowcount: int | None = None
    discovered_ids: list[str] = []

    def record(kind: str) -> None:
        with events_lock:
            events.append(kind)

    def after_cursor_execute(
        _connection,
        _cursor,
        statement,
        _parameters,
        _context,
        _executemany,
    ) -> None:
        nonlocal discovery_seen
        if external_in_progress.is_set():
            return

        sql = str(statement).lstrip()
        sql_lower = sql.lower()
        if (
            not discovery_seen
            and sql_lower.startswith("select")
            and "jobs" in sql_lower
            and "available_at" in sql_lower
            and "status" in sql_lower
            and "attempts" in sql_lower
        ):
            discovery_seen = True
            record("discovery")
            discovery_event.set()
            if not proceed_event.wait(timeout=TASK_TIMEOUT_SECONDS):
                raise RuntimeError("timed out waiting for external cancellation")
            return

        if sql.upper().startswith("UPDATE JOBS"):
            rowcount = int(_cursor.rowcount) if _cursor.rowcount is not None else -1
            record("update")
            with events_lock:
                updates.append((sql.upper(), rowcount))

    event.listen(engine, "after_cursor_execute", after_cursor_execute)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(_claim_once, engine, _request(limit=limit))
            try:
                if not discovery_event.wait(timeout=TASK_TIMEOUT_SECONDS):
                    raise AssertionError("claim discovery SELECT was not intercepted")

                external_in_progress.set()
                try:
                    with _session_factory(engine)() as external_session:
                        discovered = discover_executable_jobs(
                            external_session, now=NOW, limit=limit
                        )
                        discovered_ids = [job.id for job in discovered]
                        if not discovered_ids:
                            raise AssertionError(
                                "external discovery returned no candidates"
                            )
                        first_id = discovered_ids[0]

                        result = external_session.execute(
                            update(Job.__table__)
                            .where(
                                Job.__table__.c.id == first_id,
                                Job.__table__.c.status == JOB_STATUS_QUEUED,
                            )
                            .values(status=JOB_STATUS_CANCELLED)
                        )
                        external_rowcount = int(result.rowcount)
                        record("external_update")
                        if external_rowcount != 1:
                            raise AssertionError(
                                "external cancellation did not update exactly one row"
                            )
                        external_session.commit()
                    external_committed = True
                finally:
                    external_in_progress.clear()
                    record(
                        "external_commit" if external_committed else "external_rollback"
                    )
                    proceed_event.set()

                claimed = future.result(timeout=TASK_TIMEOUT_SECONDS)
            finally:
                proceed_event.set()
    finally:
        event.remove(engine, "after_cursor_execute", after_cursor_execute)

    return claimed, events, updates, external_rowcount, discovered_ids


def _claim_after_attempt_budget_exhausted(
    engine, job_id: str, max_attempts: int
) -> tuple[list[ClaimedJob], list[str], list[tuple[str, int]], int | None]:
    events: list[str] = []
    updates: list[tuple[str, int]] = []
    events_lock = threading.Lock()
    discovery_event = threading.Event()
    proceed_event = threading.Event()
    external_in_progress = threading.Event()
    discovery_seen = False
    external_committed = False
    external_rowcount: int | None = None

    def record(kind: str) -> None:
        with events_lock:
            events.append(kind)

    def after_cursor_execute(
        _connection,
        _cursor,
        statement,
        _parameters,
        _context,
        _executemany,
    ) -> None:
        nonlocal discovery_seen
        if external_in_progress.is_set():
            return

        sql = str(statement).lstrip()
        sql_lower = sql.lower()
        if (
            not discovery_seen
            and sql_lower.startswith("select")
            and "jobs" in sql_lower
            and "available_at" in sql_lower
            and "status" in sql_lower
            and "attempts" in sql_lower
        ):
            discovery_seen = True
            record("discovery")
            discovery_event.set()
            if not proceed_event.wait(timeout=TASK_TIMEOUT_SECONDS):
                raise RuntimeError("timed out waiting for external update")
            return

        if sql.upper().startswith("UPDATE JOBS"):
            rowcount = int(_cursor.rowcount) if _cursor.rowcount is not None else -1
            record("update")
            with events_lock:
                updates.append((sql.upper(), rowcount))

    event.listen(engine, "after_cursor_execute", after_cursor_execute)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(_claim_once, engine)
            try:
                if not discovery_event.wait(timeout=TASK_TIMEOUT_SECONDS):
                    raise AssertionError("claim discovery SELECT was not intercepted")

                external_in_progress.set()
                try:
                    with _session_factory(engine)() as external_session:
                        connection = external_session.connection()
                        before = _row_state(connection, job_id)
                        assert before is not None
                        assert before["status"] == JOB_STATUS_QUEUED
                        assert before["attempts"] == 0
                        assert before["max_attempts"] == max_attempts

                        result = connection.execute(
                            update(Job.__table__)
                            .where(
                                Job.__table__.c.id == job_id,
                                Job.__table__.c.status == JOB_STATUS_QUEUED,
                                Job.__table__.c.attempts == 0,
                            )
                            .values(attempts=max_attempts)
                        )
                        external_rowcount = int(result.rowcount)
                        record("external_update")
                        if external_rowcount != 1:
                            raise AssertionError(
                                "external attempt-budget update did not "
                                "affect exactly one row"
                            )
                        external_session.commit()
                    external_committed = True
                finally:
                    external_in_progress.clear()
                    record(
                        "external_commit" if external_committed else "external_rollback"
                    )
                    proceed_event.set()

                claimed = future.result(timeout=TASK_TIMEOUT_SECONDS)
            finally:
                proceed_event.set()
    finally:
        event.remove(engine, "after_cursor_execute", after_cursor_execute)

    return claimed, events, updates, external_rowcount


def _claim_after_job_type_change(
    engine,
    *,
    job_id: str,
    original_job_type: str,
    changed_job_type: str,
) -> tuple[list[ClaimedJob], list[str], list[tuple[str, int]], int | None]:
    events: list[str] = []
    updates: list[tuple[str, int]] = []
    events_lock = threading.Lock()
    discovery_event = threading.Event()
    proceed_event = threading.Event()
    external_in_progress = threading.Event()
    discovery_seen = False
    external_committed = False
    external_rowcount: int | None = None

    def record(kind: str) -> None:
        with events_lock:
            events.append(kind)

    def after_cursor_execute(
        _connection,
        _cursor,
        statement,
        _parameters,
        _context,
        _executemany,
    ) -> None:
        nonlocal discovery_seen
        if external_in_progress.is_set():
            return

        sql = str(statement).lstrip()
        sql_lower = sql.lower()
        if (
            not discovery_seen
            and sql_lower.startswith("select")
            and "jobs" in sql_lower
            and "available_at" in sql_lower
            and "status" in sql_lower
            and "attempts" in sql_lower
        ):
            discovery_seen = True
            record("discovery")
            discovery_event.set()
            if not proceed_event.wait(timeout=TASK_TIMEOUT_SECONDS):
                raise RuntimeError("timed out waiting for external update")
            return

        if sql.upper().startswith("UPDATE JOBS"):
            rowcount = int(_cursor.rowcount) if _cursor.rowcount is not None else -1
            record("update")
            with events_lock:
                updates.append((sql.upper(), rowcount))

    event.listen(engine, "after_cursor_execute", after_cursor_execute)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(_claim_once, engine)
            try:
                if not discovery_event.wait(timeout=TASK_TIMEOUT_SECONDS):
                    raise AssertionError("claim discovery SELECT was not intercepted")

                external_in_progress.set()
                try:
                    with _session_factory(engine)() as external_session:
                        connection = external_session.connection()
                        before = _row_state(connection, job_id)
                        assert before is not None
                        assert before["status"] == JOB_STATUS_QUEUED
                        assert before["job_type"] == original_job_type
                        assert before["attempts"] == 0

                        result = connection.execute(
                            update(Job.__table__)
                            .where(
                                Job.__table__.c.id == job_id,
                                Job.__table__.c.status == JOB_STATUS_QUEUED,
                                Job.__table__.c.job_type == original_job_type,
                            )
                            .values(job_type=changed_job_type)
                        )
                        external_rowcount = int(result.rowcount)
                        record("external_update")
                        if external_rowcount != 1:
                            raise AssertionError(
                                "external job-type update did not "
                                "affect exactly one row"
                            )
                        external_session.commit()
                    external_committed = True
                finally:
                    external_in_progress.clear()
                    record(
                        "external_commit" if external_committed else "external_rollback"
                    )
                    proceed_event.set()

                claimed = future.result(timeout=TASK_TIMEOUT_SECONDS)
            finally:
                proceed_event.set()
    finally:
        event.remove(engine, "after_cursor_execute", after_cursor_execute)

    return claimed, events, updates, external_rowcount


def test_claim_mysql_successful_claim_sets_running_and_preserves_legacy_locks(
    mysql_engine,
) -> None:
    job_id = "10000000-0000-4000-8000-000000000001"
    _seed_jobs(
        mysql_engine,
        [
            _make_job(
                job_id=job_id,
                locked_at=LEGACY_LOCKED_AT,
                locked_by=LEGACY_LOCKED_BY,
            )
        ],
    )
    before = _fresh_row_state(mysql_engine, job_id)
    assert before is not None
    assert before["status"] == JOB_STATUS_QUEUED
    assert before["attempts"] == 0

    with _session_factory(mysql_engine)() as session:
        claimed = claim_executable_jobs(session, _request())
        assert len(claimed) == 1
        in_transaction = _row_state(session, job_id)
        assert in_transaction is not None
        assert in_transaction["status"] == JOB_STATUS_RUNNING
        assert in_transaction["attempts"] == 1
        session.commit()

    after = _fresh_row_state(mysql_engine, job_id)
    assert after is not None
    item = claimed[0]
    assert isinstance(item, ClaimedJob)
    assert item.job_id == job_id
    assert item.job_type == "repo_snapshot_sync"
    assert item.attempts == 1
    assert item.max_attempts == 3

    assert after["status"] == JOB_STATUS_RUNNING
    assert after["attempts"] == 1
    assert after["started_at"] == NOW
    assert after["lease_expires_at"] == NOW + timedelta(seconds=LEASE_SECONDS)
    assert after["lease_token"] == item.lease_token
    _assert_canonical_uuid4(str(after["lease_token"]))

    assert after["locked_at"] == LEGACY_LOCKED_AT
    assert after["locked_by"] == LEGACY_LOCKED_BY
    for field in IMMUTABLE_CLAIM_FIELDS:
        assert after[field] == before[field], field


def test_claim_mysql_attempt_budget_allows_only_one_claim(mysql_engine) -> None:
    job_id = "10000000-0000-4000-8000-000000000002"
    _seed_jobs(mysql_engine, [_make_job(job_id=job_id, attempts=0, max_attempts=3)])

    with _session_factory(mysql_engine)() as session:
        first = claim_executable_jobs(session, _request())
        assert len(first) == 1
        session.commit()

    with _session_factory(mysql_engine)() as session:
        second = claim_executable_jobs(session, _request())
        assert second == []
        session.rollback()

    state = _fresh_row_state(mysql_engine, job_id)
    assert state is not None
    assert state["status"] == JOB_STATUS_RUNNING
    assert state["attempts"] == 1
    assert state["lease_token"] == first[0].lease_token


def test_claim_mysql_lease_values_use_utc_second_precision(mysql_engine) -> None:
    job_id = "10000000-0000-4000-8000-000000000003"
    now = datetime(2026, 2, 3, 4, 5, 6)
    lease_seconds = 90
    expiry = now + timedelta(seconds=lease_seconds)
    _seed_jobs(mysql_engine, [_make_job(job_id=job_id, available_at=now)])

    with _session_factory(mysql_engine)() as session:
        claimed = claim_executable_jobs(
            session, _request(now=now, lease_seconds=lease_seconds)
        )
        assert len(claimed) == 1
        session.commit()

    state = _fresh_row_state(mysql_engine, job_id)
    assert state is not None
    item = claimed[0]

    _assert_utc_second_precision(now)
    _assert_utc_second_precision(expiry)
    _assert_utc_second_precision(item.lease_expires_at)
    _assert_utc_second_precision(item.started_at or now)
    _assert_utc_second_precision(state["lease_expires_at"])
    _assert_utc_second_precision(state["started_at"])

    assert item.lease_expires_at == expiry
    assert item.started_at == now
    assert item.available_at == now
    _assert_canonical_uuid4(item.lease_token)

    assert state["lease_token"] == item.lease_token
    assert state["lease_expires_at"] == expiry
    assert state["started_at"] == now
    assert state["available_at"] == now


def test_claim_mysql_skips_future_exhausted_and_non_queued_jobs(
    mysql_engine,
) -> None:
    eligible_id = "30000000-0000-4000-8000-000000000001"
    future_id = "30000000-0000-4000-8000-000000000002"
    exhausted_id = "30000000-0000-4000-8000-000000000003"
    running_id = "30000000-0000-4000-8000-000000000004"
    succeeded_id = "30000000-0000-4000-8000-000000000005"
    failed_id = "30000000-0000-4000-8000-000000000006"
    cancelled_id = "30000000-0000-4000-8000-000000000007"
    exhausted_status_id = "30000000-0000-4000-8000-000000000008"

    _seed_jobs(
        mysql_engine,
        [
            _make_job(
                job_id=eligible_id,
                available_at=NOW - timedelta(seconds=1),
            ),
            _make_job(job_id=future_id, available_at=NOW + timedelta(seconds=60)),
            _make_job(job_id=exhausted_id, attempts=3, max_attempts=3),
            _make_job(job_id=running_id, status=JOB_STATUS_RUNNING, attempts=1),
            _make_job(job_id=succeeded_id, status=JOB_STATUS_SUCCEEDED, attempts=1),
            _make_job(job_id=failed_id, status=JOB_STATUS_FAILED, attempts=1),
            _make_job(job_id=cancelled_id, status=JOB_STATUS_CANCELLED, attempts=1),
            _make_job(
                job_id=exhausted_status_id,
                status=JOB_STATUS_EXHAUSTED,
                attempts=3,
                max_attempts=3,
            ),
        ],
    )

    before = {
        job_id: _fresh_row_state(mysql_engine, job_id)
        for job_id in (
            future_id,
            exhausted_id,
            running_id,
            succeeded_id,
            failed_id,
            cancelled_id,
            exhausted_status_id,
        )
    }

    with _session_factory(mysql_engine)() as session:
        claimed = claim_executable_jobs(session, _request())
        assert _claimed_ids(claimed) == [eligible_id]
        session.commit()

    for job_id, before_state in before.items():
        after_state = _fresh_row_state(mysql_engine, job_id)
        assert before_state is not None
        assert after_state is not None
        assert after_state["status"] == before_state["status"]
        assert after_state["attempts"] == before_state["attempts"]
        assert after_state["lease_token"] is None
        assert after_state["started_at"] is None

    eligible_state = _fresh_row_state(mysql_engine, eligible_id)
    assert eligible_state is not None
    assert eligible_state["status"] == JOB_STATUS_RUNNING
    assert eligible_state["attempts"] == 1


def test_claim_mysql_job_type_filter_claims_only_selected_type(
    mysql_engine,
) -> None:
    analysis_id = "40000000-0000-4000-8000-000000000001"
    repo_id = "40000000-0000-4000-8000-000000000002"
    _seed_jobs(
        mysql_engine,
        [
            _make_job(
                job_id=analysis_id,
                job_type="analysis_run",
                available_at=NOW - timedelta(seconds=2),
            ),
            _make_job(
                job_id=repo_id,
                available_at=NOW - timedelta(seconds=1),
            ),
        ],
    )

    with _session_factory(mysql_engine)() as session:
        claimed = claim_executable_jobs(session, _request(job_type="analysis_run"))
        assert _claimed_ids(claimed) == [analysis_id]
        assert claimed[0].job_type == "analysis_run"
        session.commit()

    analysis_state = _fresh_row_state(mysql_engine, analysis_id)
    repo_state = _fresh_row_state(mysql_engine, repo_id)
    assert analysis_state is not None
    assert repo_state is not None
    assert analysis_state["status"] == JOB_STATUS_RUNNING
    assert analysis_state["attempts"] == 1
    assert repo_state["status"] == JOB_STATUS_QUEUED
    assert repo_state["attempts"] == 0
    assert repo_state["lease_token"] is None


def test_claim_mysql_changes_are_visible_in_caller_transaction_and_after_commit(
    mysql_engine,
) -> None:
    job_id = "50000000-0000-4000-8000-000000000001"
    _seed_jobs(mysql_engine, [_make_job(job_id=job_id)])

    with _session_factory(mysql_engine)() as session:
        claimed = claim_executable_jobs(session, _request())
        assert len(claimed) == 1

        in_transaction = _row_state(session, job_id)
        assert in_transaction is not None
        assert in_transaction["status"] == JOB_STATUS_RUNNING
        assert in_transaction["attempts"] == 1

        outside = _fresh_row_state(mysql_engine, job_id)
        assert outside is not None
        assert outside["status"] == JOB_STATUS_QUEUED
        assert outside["attempts"] == 0
        assert outside["lease_token"] is None

        session.commit()

    committed = _fresh_row_state(mysql_engine, job_id)
    assert committed is not None
    assert committed["status"] == JOB_STATUS_RUNNING
    assert committed["attempts"] == 1
    assert committed["lease_token"] == claimed[0].lease_token


def test_claim_mysql_caller_rollback_restores_original_row(mysql_engine) -> None:
    job_id = "50000000-0000-4000-8000-000000000002"
    _seed_jobs(mysql_engine, [_make_job(job_id=job_id)])

    with _session_factory(mysql_engine)() as session:
        claimed = claim_executable_jobs(session, _request())
        assert len(claimed) == 1
        in_transaction = _row_state(session, job_id)
        assert in_transaction is not None
        assert in_transaction["status"] == JOB_STATUS_RUNNING
        assert in_transaction["attempts"] == 1
        session.rollback()

    restored = _fresh_row_state(mysql_engine, job_id)
    assert restored is not None
    assert restored["status"] == JOB_STATUS_QUEUED
    assert restored["attempts"] == 0
    assert restored["lease_token"] is None
    assert restored["lease_expires_at"] is None
    assert restored["started_at"] is None


def test_claim_mysql_respects_discovery_order_and_requested_limit(
    mysql_engine,
) -> None:
    third_id = "60000000-0000-4000-8000-000000000003"
    first_id = "60000000-0000-4000-8000-000000000001"
    second_id = "60000000-0000-4000-8000-000000000002"
    fourth_id = "60000000-0000-4000-8000-000000000004"

    _seed_jobs(
        mysql_engine,
        [
            _make_job(
                job_id=third_id,
                available_at=NOW - timedelta(seconds=3),
            ),
            _make_job(
                job_id=first_id,
                available_at=NOW - timedelta(seconds=2),
            ),
            _make_job(
                job_id=second_id,
                available_at=NOW - timedelta(seconds=1),
            ),
            _make_job(job_id=fourth_id, available_at=NOW),
        ],
    )

    with _session_factory(mysql_engine)() as session:
        claimed = claim_executable_jobs(session, _request(limit=2))
        assert _claimed_ids(claimed) == [third_id, first_id]
        session.commit()

    claimed_states = [
        _fresh_row_state(mysql_engine, third_id),
        _fresh_row_state(mysql_engine, first_id),
    ]
    unclaimed_states = [
        _fresh_row_state(mysql_engine, second_id),
        _fresh_row_state(mysql_engine, fourth_id),
    ]

    for state in claimed_states:
        assert state is not None
        assert state["status"] == JOB_STATUS_RUNNING
        assert state["attempts"] == 1
    for state in unclaimed_states:
        assert state is not None
        assert state["status"] == JOB_STATUS_QUEUED
        assert state["attempts"] == 0
        assert state["lease_token"] is None


def test_claim_mysql_two_concurrent_claimers_one_winner(mysql_engine) -> None:
    job_id = "70000000-0000-4000-8000-000000000001"
    _seed_jobs(mysql_engine, [_make_job(job_id=job_id)])
    before = _fresh_row_state(mysql_engine, job_id)
    assert before is not None
    assert before["status"] == JOB_STATUS_QUEUED
    assert before["attempts"] == 0

    results, events, updates = _run_concurrent_claims(
        mysql_engine, CONCURRENT_WORKER_IDS
    )

    assert set(results) == {0, 1}
    assert all(status == "ok" for status, _, _, _ in results.values()), results

    connection_ids = [results[index][3] for index in (0, 1)]
    assert all(
        isinstance(connection_id, int) and connection_id > 0
        for connection_id in connection_ids
    ), connection_ids
    assert connection_ids[0] != connection_ids[1]

    claims = [results[index][1] for index in (0, 1)]
    assert sorted(len(claim) for claim in claims) == [0, 1]
    winner_index = next(index for index, claim in enumerate(claims) if claim)
    loser_index = 1 - winner_index
    winner = claims[winner_index][0]
    loser = claims[loser_index]

    assert isinstance(winner, ClaimedJob)
    assert winner.job_id == job_id
    assert winner.attempts == 1
    assert loser == []
    _assert_canonical_uuid4(winner.lease_token)

    # Exactly one eligible row exists, so these two discovery SELECTs both saw
    # the same candidate. The barrier guarantees neither UPDATE ran before both
    # discovery SELECTs completed.
    discovery_indices = [
        index for index, kind in enumerate(events) if kind == "discovery"
    ]
    update_indices = [index for index, kind in enumerate(events) if kind == "update"]
    assert len(discovery_indices) == 2
    assert len(update_indices) == 2
    assert max(discovery_indices) < min(update_indices)

    assert len(updates) == 2
    assert sorted(rowcount for _, rowcount in updates) == [0, 1]
    for sql, _rowcount in updates:
        assert "FOR UPDATE" not in sql
        assert "SKIP LOCKED" not in sql
        assert "LOCKED_AT" not in sql
        assert "LOCKED_BY" not in sql

    state = _fresh_row_state(mysql_engine, job_id)
    assert state is not None
    assert state["status"] == JOB_STATUS_RUNNING
    assert state["attempts"] == 1
    assert state["lease_token"] == winner.lease_token
    assert state["lease_expires_at"] == NOW + timedelta(seconds=LEASE_SECONDS)
    assert state["started_at"] == NOW


def test_claim_mysql_revalidates_eligibility_after_discovery(mysql_engine) -> None:
    job_id = "80000000-0000-4000-8000-000000000001"
    available_at = NOW - timedelta(seconds=1)
    _seed_jobs(
        mysql_engine,
        [_make_job(job_id=job_id, available_at=available_at, max_attempts=3)],
    )
    before = _fresh_row_state(mysql_engine, job_id)
    assert before is not None
    assert before["status"] == JOB_STATUS_QUEUED
    assert before["attempts"] == 0
    assert before["available_at"] == available_at
    assert before["lease_token"] is None
    assert before["lease_expires_at"] is None
    assert before["started_at"] is None

    claimed, events, updates, external_rowcount, discovered_ids = (
        _claim_after_external_cancel(mysql_engine, job_id)
    )

    # The intercepted discovery moment still saw the queued candidate, and the
    # independent transaction committed the status change before the claim
    # service was allowed to continue to its conditional UPDATE.
    assert discovered_ids == [job_id]
    assert external_rowcount == 1
    assert claimed == []

    assert events.count("discovery") == 1
    assert events.count("external_update") == 1
    assert events.count("external_commit") == 1
    assert events.count("update") == 1
    assert "external_rollback" not in events

    discovery_index = events.index("discovery")
    external_update_index = events.index("external_update")
    external_commit_index = events.index("external_commit")
    update_index = events.index("update")
    assert (
        discovery_index < external_update_index < external_commit_index < update_index
    )

    assert len(updates) == 1
    sql, rowcount = updates[0]
    assert rowcount == 0
    assert "LEASE_TOKEN" in sql
    assert "ATTEMPTS" in sql
    assert "FOR UPDATE" not in sql
    assert "SKIP LOCKED" not in sql

    state = _fresh_row_state(mysql_engine, job_id)
    assert state is not None
    assert state["status"] == JOB_STATUS_CANCELLED
    assert state["attempts"] == 0
    assert state["lease_token"] is None
    assert state["lease_expires_at"] is None
    assert state["started_at"] is None
    assert state["locked_at"] is None
    assert state["locked_by"] is None


def test_claim_mysql_continues_after_first_candidate_loses_eligibility(
    mysql_engine,
) -> None:
    first_id = "90000000-0000-4000-8000-000000000001"
    second_id = "90000000-0000-4000-8000-000000000002"
    third_id = "90000000-0000-4000-8000-000000000003"
    first_at = NOW - timedelta(seconds=3)
    second_at = NOW - timedelta(seconds=2)
    third_at = NOW - timedelta(seconds=1)
    expected_order = [first_id, second_id, third_id]

    _seed_jobs(
        mysql_engine,
        [
            _make_job(job_id=first_id, available_at=first_at),
            _make_job(job_id=second_id, available_at=second_at),
            _make_job(job_id=third_id, available_at=third_at),
        ],
    )
    for job_id in expected_order:
        before = _fresh_row_state(mysql_engine, job_id)
        assert before is not None
        assert before["status"] == JOB_STATUS_QUEUED
        assert before["attempts"] == 0
        assert before["lease_token"] is None

    claimed, events, updates, external_rowcount, discovered_ids = (
        _claim_batch_after_first_cancelled(mysql_engine, limit=3)
    )

    # The external probe observes the original discovery snapshot before the
    # first candidate is cancelled; the claim thread remains blocked until that
    # cancellation is committed.
    assert discovered_ids == expected_order
    assert external_rowcount == 1
    assert _claimed_ids(claimed) == [second_id, third_id]
    assert len(claimed) == 2
    assert all(isinstance(item, ClaimedJob) for item in claimed)

    claimed_by_id = {item.job_id: item for item in claimed}
    assert set(claimed_by_id) == {second_id, third_id}
    tokens = [item.lease_token for item in claimed]
    for token in tokens:
        _assert_canonical_uuid4(token)
    assert len(set(tokens)) == 2

    assert events.count("discovery") == 1
    assert events.count("external_update") == 1
    assert events.count("external_commit") == 1
    assert events.count("update") == 3
    assert "external_rollback" not in events

    discovery_index = events.index("discovery")
    external_update_index = events.index("external_update")
    external_commit_index = events.index("external_commit")
    update_indices = [index for index, kind in enumerate(events) if kind == "update"]
    assert len(update_indices) == 3
    assert (
        discovery_index
        < external_update_index
        < external_commit_index
        < update_indices[0]
    )

    assert len(updates) == 3
    assert [rowcount for _, rowcount in updates] == [0, 1, 1]
    for sql, _rowcount in updates:
        assert "LEASE_TOKEN" in sql
        assert "ATTEMPTS" in sql
        assert "FOR UPDATE" not in sql
        assert "SKIP LOCKED" not in sql

    for item, expected_id, expected_at in (
        (claimed[0], second_id, second_at),
        (claimed[1], third_id, third_at),
    ):
        assert item.job_id == expected_id
        assert item.attempts == 1
        assert item.max_attempts == 3
        assert item.available_at == expected_at
        assert item.started_at == NOW
        assert item.lease_expires_at == NOW + timedelta(seconds=LEASE_SECONDS)
        _assert_utc_second_precision(item.started_at)
        _assert_utc_second_precision(item.lease_expires_at)

    first_state = _fresh_row_state(mysql_engine, first_id)
    assert first_state is not None
    assert first_state["status"] == JOB_STATUS_CANCELLED
    assert first_state["attempts"] == 0
    assert first_state["lease_token"] is None
    assert first_state["lease_expires_at"] is None
    assert first_state["started_at"] is None
    assert first_state["id"] not in claimed_by_id

    for job_id, expected_at in (
        (second_id, second_at),
        (third_id, third_at),
    ):
        state = _fresh_row_state(mysql_engine, job_id)
        item = claimed_by_id[job_id]
        assert state is not None
        assert state["status"] == JOB_STATUS_RUNNING
        assert state["attempts"] == 1
        assert state["available_at"] == expected_at
        assert state["lease_token"] == item.lease_token
        assert state["lease_expires_at"] == NOW + timedelta(seconds=LEASE_SECONDS)
        assert state["started_at"] == NOW


def test_claim_mysql_revalidates_attempt_budget_after_discovery(mysql_engine) -> None:
    job_id = "a0000000-0000-4000-8000-000000000001"
    max_attempts = 3
    available_at = NOW - timedelta(seconds=1)
    _seed_jobs(
        mysql_engine,
        [
            _make_job(
                job_id=job_id,
                available_at=available_at,
                attempts=0,
                max_attempts=max_attempts,
            )
        ],
    )
    before = _fresh_row_state(mysql_engine, job_id)
    assert before is not None
    assert before["status"] == JOB_STATUS_QUEUED
    assert before["attempts"] == 0
    assert before["max_attempts"] == max_attempts
    assert before["available_at"] == available_at
    assert before["lease_token"] is None

    claimed, events, updates, external_rowcount = _claim_after_attempt_budget_exhausted(
        mysql_engine, job_id, max_attempts
    )

    assert external_rowcount == 1
    assert claimed == []

    assert events.count("discovery") == 1
    assert events.count("external_update") == 1
    assert events.count("external_commit") == 1
    assert events.count("update") == 1
    assert "external_rollback" not in events

    discovery_index = events.index("discovery")
    external_update_index = events.index("external_update")
    external_commit_index = events.index("external_commit")
    update_index = events.index("update")
    assert (
        discovery_index < external_update_index < external_commit_index < update_index
    )

    assert len(updates) == 1
    sql, rowcount = updates[0]
    assert rowcount == 0
    assert "ATTEMPTS < JOBS.MAX_ATTEMPTS" in sql
    assert "FOR UPDATE" not in sql
    assert "SKIP LOCKED" not in sql

    state = _fresh_row_state(mysql_engine, job_id)
    assert state is not None
    assert state["status"] == JOB_STATUS_QUEUED
    assert state["attempts"] == max_attempts
    assert state["max_attempts"] == max_attempts
    assert state["available_at"] == available_at
    assert state["lease_token"] is None
    assert state["lease_expires_at"] is None
    assert state["started_at"] is None
    assert state["locked_at"] is None
    assert state["locked_by"] is None


def test_claim_mysql_revalidates_job_type_after_discovery(mysql_engine) -> None:
    job_id = "b0000000-0000-4000-8000-000000000001"
    original_job_type = "analysis_run"
    changed_job_type = "repo_snapshot_sync"
    _seed_jobs(
        mysql_engine,
        [
            _make_job(
                job_id=job_id,
                job_type=original_job_type,
                available_at=NOW - timedelta(seconds=1),
            )
        ],
    )
    before = _fresh_row_state(mysql_engine, job_id)
    assert before is not None
    assert before["status"] == JOB_STATUS_QUEUED
    assert before["job_type"] == original_job_type
    assert before["attempts"] == 0
    assert before["lease_token"] is None

    claimed, events, updates, external_rowcount = _claim_after_job_type_change(
        mysql_engine,
        job_id=job_id,
        original_job_type=original_job_type,
        changed_job_type=changed_job_type,
    )

    assert external_rowcount == 1
    assert claimed == []

    assert events.count("discovery") == 1
    assert events.count("external_update") == 1
    assert events.count("external_commit") == 1
    assert events.count("update") == 1
    assert "external_rollback" not in events

    discovery_index = events.index("discovery")
    external_update_index = events.index("external_update")
    external_commit_index = events.index("external_commit")
    update_index = events.index("update")
    assert (
        discovery_index < external_update_index < external_commit_index < update_index
    )

    assert len(updates) == 1
    sql, rowcount = updates[0]
    assert rowcount == 0
    assert "JOBS.JOB_TYPE =" in sql
    assert "FOR UPDATE" not in sql
    assert "SKIP LOCKED" not in sql

    state = _fresh_row_state(mysql_engine, job_id)
    assert state is not None
    assert state["status"] == JOB_STATUS_QUEUED
    assert state["job_type"] == changed_job_type
    assert state["attempts"] == before["attempts"]
    assert state["lease_token"] == before["lease_token"]
    assert state["lease_expires_at"] == before["lease_expires_at"]
    assert state["started_at"] == before["started_at"]
    assert state["locked_at"] == before["locked_at"]
    assert state["locked_by"] == before["locked_by"]
    assert state["lease_token"] is None
    assert state["lease_expires_at"] is None
    assert state["started_at"] is None
    assert state["locked_at"] is None
    assert state["locked_by"] is None

    # Only the external job_type update (and its automatic updated_at refresh)
    # changed the persisted row; the claim service must not have written it.
    before_remaining = dict(before)
    after_remaining = dict(state)
    before_remaining.pop("job_type")
    after_remaining.pop("job_type")
    before_remaining.pop("updated_at", None)
    after_remaining.pop("updated_at", None)
    assert after_remaining == before_remaining
