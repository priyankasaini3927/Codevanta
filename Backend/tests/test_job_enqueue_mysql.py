"""Opt-in real MySQL integration tests for the enqueue foundation.

These tests never fall back to the application database. They run only when
``CODEVANTA_TEST_MYSQL_URL`` names an explicitly isolated
``codevanta_enqueue_test_*`` scratch database. The URL is never printed.

The concurrency tests use separate sessions/connections in separate threads and
deterministic barrier synchronisation. They do not monkeypatch
``_load_job_by_key`` or otherwise simulate the database race.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import event, func, inspect, select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.core.exceptions import JobEnqueueValidationError, JobIdempotencyConflictError
from app.core.job_lifecycle import (
    JOB_KIND_EXECUTABLE,
    JOB_KIND_MARKER,
    JOB_STATUS_COMPLETED,
    JOB_STATUS_QUEUED,
    MARKER_IDEMPOTENCY_NAMESPACE_WEBHOOK,
    MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY,
    marker_idempotency_key,
)
from app.models.job import Job
from app.services import job_enqueue_service
from app.services.job_enqueue_service import enqueue_executable_job
from tests.mysql_test_support import (
    create_scratch_engine,
    mysql_scratch_url,
    reset_scratch_database,
)

REPO_ID = "11111111-1111-4111-8111-111111111111"
OTHER_REPO_ID = "22222222-2222-4222-8222-222222222222"
USER_ID = "33333333-3333-4333-8333-333333333333"
COMMIT_SHA = "a" * 40
ENQUEUE_DB_PREFIX = "codevanta_enqueue_test_"
BARRIER_TIMEOUT_SECONDS = 10
TASK_TIMEOUT_SECONDS = 30


@pytest.fixture
def mysql_engine():
    url = mysql_scratch_url(allowed_prefixes=(ENQUEUE_DB_PREFIX,))
    engine = create_scratch_engine(
        url,
        pool_size=6,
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
    """Return a session factory matching production SessionLocal(autoflush=False)."""
    return sessionmaker(
        bind=engine,
        autoflush=autoflush,
        autocommit=False,
        expire_on_commit=False,
    )


def _assert_repeatable_read(engine) -> str:
    """Verify MySQL session isolation is REPEATABLE-READ before concurrency tests.

    Concurrency guarantees verified under REPEATABLE-READ:
    - Two concurrent transactions can each see no row on their initial SELECT.
    - InnoDB's unique index on ``jobs.idempotency_key`` serializes the insert.
    - The loser rolls back only its connection-level SAVEPOINT and issues a
      locking ``SELECT ... FOR UPDATE`` which reads the winner's latest
      committed row despite REPEATABLE-READ snapshot isolation.
    """
    with engine.connect() as connection:
        isolation = (
            str(connection.execute(text("SELECT @@transaction_isolation")).scalar_one())
            .strip()
            .upper()
        )
    assert isolation == "REPEATABLE-READ", (
        f"Expected MySQL transaction isolation REPEATABLE-READ, got {isolation!r}."
    )
    return isolation


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _snapshot_payload(
    repository_id: str = REPO_ID,
    user_id: str = USER_ID,
) -> dict[str, str]:
    return {"repository_id": repository_id, "user_id": user_id}


def _executable_values(idempotency_key: str, **overrides):
    values = {
        "id": str(uuid4()),
        "job_kind": JOB_KIND_EXECUTABLE,
        "job_type": "repo_snapshot_sync",
        "payload": _snapshot_payload(),
        "status": JOB_STATUS_QUEUED,
        "available_at": _now(),
        "attempts": 0,
        "max_attempts": 3,
        "idempotency_key": idempotency_key,
    }
    values.update(overrides)
    return values


def _marker_values(idempotency_key: str):
    now = _now()
    return {
        "id": str(uuid4()),
        "job_kind": JOB_KIND_MARKER,
        "job_type": MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY,
        "payload": {},
        "status": JOB_STATUS_COMPLETED,
        "available_at": now,
        "completed_at": now,
        "idempotency_key": idempotency_key,
    }


def _insert_direct(engine, values) -> None:
    with engine.begin() as connection:
        connection.execute(Job.__table__.insert().values(**values))


def _count_key(engine, idempotency_key: str) -> int:
    with engine.connect() as connection:
        return int(
            connection.execute(
                select(func.count())
                .select_from(Job)
                .where(Job.idempotency_key == idempotency_key)
            ).scalar_one()
        )


@contextmanager
def _capture_state_at_savepoint(session: Session, obj: Job):
    savepoint_states: list[bool] = []

    with session.no_autoflush:
        connection = session.connection()

    def before_cursor_execute(
        _connection,
        _cursor,
        statement,
        _parameters,
        _context,
        _executemany,
    ) -> None:
        if str(statement).lstrip().upper().startswith("SAVEPOINT"):
            savepoint_states.append(inspect(obj).pending)

    event.listen(connection, "before_cursor_execute", before_cursor_execute)

    try:
        yield savepoint_states
    finally:
        event.remove(connection, "before_cursor_execute", before_cursor_execute)


@contextmanager
def _barrier_on_first_key_select(engine, parties: int = 2):
    """Hold both callers until each has completed its first key lookup."""
    local = threading.local()
    barrier = threading.Barrier(parties, timeout=BARRIER_TIMEOUT_SECONDS)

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
        if sql.startswith("select") and "jobs" in sql and "idempotency_key" in sql:
            local.seen = True
            barrier.wait(timeout=BARRIER_TIMEOUT_SECONDS)

    event.listen(engine, "after_cursor_execute", after_cursor_execute)
    try:
        yield
    finally:
        event.remove(engine, "after_cursor_execute", after_cursor_execute)


def _enqueue_worker(
    engine,
    key: str,
    payload: dict,
    results: dict,
    results_lock: threading.Lock,
    index: int,
) -> None:
    session_factory = _session_factory(engine, autoflush=False)
    with session_factory() as session:
        try:
            job = enqueue_executable_job(
                session,
                "repo_snapshot_sync",
                payload,
                key,
                3,
            )
            session.commit()
            with results_lock:
                results[index] = ("ok", job.id)
        except (
            JobEnqueueValidationError,
            JobIdempotencyConflictError,
            IntegrityError,
        ) as exc:
            session.rollback()
            with results_lock:
                results[index] = ("error", type(exc).__name__)
        except Exception:
            session.rollback()
            raise


def _run_concurrent_enqueues(engine, key: str, payloads: tuple[dict, dict]):
    _assert_repeatable_read(engine)
    results: dict[int, tuple[str, str]] = {}
    results_lock = threading.Lock()
    stats = {"inserts": 0, "savepoint_rollbacks": 0}
    stats_lock = threading.Lock()

    def before_cursor_execute(
        _connection,
        _cursor,
        statement,
        _parameters,
        _context,
        _executemany,
    ) -> None:
        sql = str(statement).lstrip().upper()
        if sql.startswith("INSERT INTO JOBS"):
            with stats_lock:
                stats["inserts"] += 1
        if "ROLLBACK TO SAVEPOINT" in sql:
            with stats_lock:
                stats["savepoint_rollbacks"] += 1

    event.listen(engine, "before_cursor_execute", before_cursor_execute)
    try:
        with (
            _barrier_on_first_key_select(engine),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            futures = [
                pool.submit(
                    _enqueue_worker,
                    engine,
                    key,
                    payload,
                    results,
                    results_lock,
                    index,
                )
                for index, payload in enumerate(payloads)
            ]
            for future in futures:
                future.result(timeout=TASK_TIMEOUT_SECONDS)
    finally:
        event.remove(engine, "before_cursor_execute", before_cursor_execute)
    return results, stats


def test_mysql_same_key_same_payload_returns_one_job(mysql_engine) -> None:
    key = "repo-snapshot:mysql-same-payload"
    results, stats = _run_concurrent_enqueues(
        mysql_engine, key, (_snapshot_payload(), _snapshot_payload())
    )

    assert results[0][0] == "ok", results
    assert results[1][0] == "ok", results
    assert results[0][1] == results[1][1]
    assert _count_key(mysql_engine, key) == 1
    # Both callers reached the real InnoDB unique index; one insert lost and
    # its connection-level savepoint was rolled back before recovery.
    assert stats["inserts"] == 2
    assert stats["savepoint_rollbacks"] >= 1


def test_mysql_same_key_different_payload_raises_conflict(mysql_engine) -> None:
    key = "repo-snapshot:mysql-different-payload"
    results, _ = _run_concurrent_enqueues(
        mysql_engine,
        key,
        (_snapshot_payload(REPO_ID), _snapshot_payload(OTHER_REPO_ID)),
    )

    assert sorted(status for status, _ in results.values()) == ["error", "ok"]
    winner = next(index for index, (status, _) in results.items() if status == "ok")
    loser = next(index for index, (status, _) in results.items() if status == "error")
    assert results[loser] == ("error", JobIdempotencyConflictError.__name__)

    expected_repo_id = [REPO_ID, OTHER_REPO_ID][winner]
    with mysql_engine.connect() as connection:
        payload = connection.execute(
            select(Job.payload).where(Job.idempotency_key == key)
        ).scalar_one()
    assert payload["repository_id"] == expected_repo_id


def test_mysql_caller_owns_commit_and_rollback(mysql_engine) -> None:
    session_factory = _session_factory(mysql_engine)
    pending_key = marker_idempotency_key(
        MARKER_IDEMPOTENCY_NAMESPACE_WEBHOOK, "caller-pending"
    )
    with session_factory() as session:
        pending = Job(**_marker_values(pending_key))
        session.add(pending)
        assert inspect(pending).pending is True

        with _capture_state_at_savepoint(session, pending) as savepoint_states:
            job = enqueue_executable_job(
                session,
                "repo_snapshot_sync",
                _snapshot_payload(),
                "repo-snapshot:mysql-commit",
                3,
            )
        assert savepoint_states == [True]
        assert inspect(pending).pending is True
        assert _count_key(mysql_engine, pending_key) == 0
        session.commit()

    assert _count_key(mysql_engine, pending_key) == 1
    with mysql_engine.connect() as connection:
        assert (
            connection.execute(
                select(func.count()).select_from(Job).where(Job.id == job.id)
            ).scalar_one()
            == 1
        )

    rollback_key = "repo-snapshot:mysql-rollback"
    rollback_pending_key = marker_idempotency_key(
        MARKER_IDEMPOTENCY_NAMESPACE_WEBHOOK, "caller-rollback-pending"
    )
    with session_factory() as session:
        rollback_pending = Job(**_marker_values(rollback_pending_key))
        session.add(rollback_pending)
        assert inspect(rollback_pending).pending is True

        with _capture_state_at_savepoint(session, rollback_pending) as savepoint_states:
            enqueue_executable_job(
                session, "repo_snapshot_sync", _snapshot_payload(), rollback_key, 3
            )
        assert savepoint_states == [True]
        assert inspect(rollback_pending).pending is True
        with session.no_autoflush:
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(Job)
                    .where(Job.idempotency_key == rollback_key)
                )
                == 1
            )
        assert _count_key(mysql_engine, rollback_pending_key) == 0
        session.rollback()
    assert _count_key(mysql_engine, rollback_key) == 0
    assert _count_key(mysql_engine, rollback_pending_key) == 0


def test_mysql_autoflush_enabled_caller_keeps_pending_objects_unflushed(
    mysql_engine,
) -> None:
    """Explicitly validate F-3 on MySQL even when caller uses autoflush=True."""
    pending_key = marker_idempotency_key(
        MARKER_IDEMPOTENCY_NAMESPACE_WEBHOOK, "autoflush-true-pending"
    )
    with Session(mysql_engine, autoflush=True) as session:
        assert session.autoflush is True
        pending = Job(**_marker_values(pending_key))
        session.add(pending)

        with _capture_state_at_savepoint(session, pending) as savepoint_states:
            job = enqueue_executable_job(
                session,
                "repo_snapshot_sync",
                _snapshot_payload(),
                "repo-snapshot:mysql-autoflush-true",
                3,
            )
        assert savepoint_states == [True]
        assert inspect(pending).pending is True
        assert session.autoflush is True
        assert _count_key(mysql_engine, pending_key) == 0
        job_key = job.idempotency_key
        session.commit()

    assert _count_key(mysql_engine, pending_key) == 1
    assert _count_key(mysql_engine, job_key) == 1


def test_mysql_unrelated_integrity_error_propagates(
    mysql_engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_factory = _session_factory(mysql_engine)
    with session_factory() as session:
        existing = enqueue_executable_job(
            session,
            "repo_snapshot_sync",
            _snapshot_payload(),
            "repo-snapshot:mysql-pk-seed",
            3,
        )
        session.commit()
        existing_id = existing.id

    with session_factory() as session:
        pending_key = marker_idempotency_key(
            MARKER_IDEMPOTENCY_NAMESPACE_WEBHOOK, "integrity-pending"
        )
        session.add(Job(**_marker_values(pending_key)))
        with monkeypatch.context() as patch:
            patch.setattr(job_enqueue_service, "_new_job_id", lambda: existing_id)
            with pytest.raises(IntegrityError):
                enqueue_executable_job(
                    session,
                    "repo_snapshot_sync",
                    _snapshot_payload(OTHER_REPO_ID),
                    "repo-snapshot:mysql-pk-collision",
                    3,
                )
        session.rollback()

    assert _count_key(mysql_engine, pending_key) == 0
    assert _count_key(mysql_engine, "repo-snapshot:mysql-pk-collision") == 0


def test_mysql_binary_collation_enforces_exact_key_identity(mysql_engine) -> None:
    executable_lower = "repo-snapshot:case-a"
    executable_upper = "repo-snapshot:CASE-A"
    _insert_direct(mysql_engine, _executable_values(executable_lower))
    _insert_direct(mysql_engine, _executable_values(executable_upper))
    assert _count_key(mysql_engine, executable_lower) == 1
    assert _count_key(mysql_engine, executable_upper) == 1

    marker_lower = marker_idempotency_key(
        MARKER_IDEMPOTENCY_NAMESPACE_WEBHOOK, "delivery-abc"
    )
    marker_upper = marker_idempotency_key(
        MARKER_IDEMPOTENCY_NAMESPACE_WEBHOOK, "Delivery-ABC"
    )
    _insert_direct(mysql_engine, _marker_values(marker_lower))
    _insert_direct(mysql_engine, _marker_values(marker_upper))
    assert _count_key(mysql_engine, marker_lower) == 1
    assert _count_key(mysql_engine, marker_upper) == 1

    # Reusing an exact marker key remains an ordinary duplicate/recovery case,
    # but executable jobs are forbidden from the marker namespace entirely.
    with _session_factory(mysql_engine)() as session:
        with pytest.raises(JobEnqueueValidationError):
            enqueue_executable_job(
                session,
                "repo_snapshot_sync",
                _snapshot_payload(),
                marker_lower,
                3,
            )
        session.rollback()

    assert _count_key(mysql_engine, marker_lower) == 1


def test_mysql_pooled_connections_use_utc(mysql_engine) -> None:
    session_factory = _session_factory(mysql_engine)
    with session_factory() as first, session_factory() as second:
        first_dbapi = first.connection().connection.dbapi_connection
        second_dbapi = second.connection().connection.dbapi_connection
        assert first_dbapi is not second_dbapi
        for session in (first, second):
            time_zone, now, utc_now = session.execute(
                text("SELECT @@session.time_zone, NOW(), UTC_TIMESTAMP()")
            ).one()
            assert time_zone == "+00:00"
            assert abs((now - utc_now).total_seconds()) <= 5

    mysql_engine.dispose()
    with session_factory() as recycled:
        time_zone, now, utc_now = recycled.execute(
            text("SELECT @@session.time_zone, NOW(), UTC_TIMESTAMP()")
        ).one()
        assert time_zone == "+00:00"
        assert abs((now - utc_now).total_seconds()) <= 5


def test_mysql_job_timestamps_match_utc(mysql_engine) -> None:
    with _session_factory(mysql_engine)() as session:
        job = enqueue_executable_job(
            session,
            "analysis_run",
            {"repository_id": REPO_ID, "user_id": USER_ID, "commit_sha": COMMIT_SHA},
            "analysis-run:mysql-utc-timestamps",
            3,
        )
        session.commit()
        job_id = job.id

    with mysql_engine.connect() as connection:
        available_at, created_at, updated_at, utc_now = connection.execute(
            text(
                "SELECT available_at, created_at, updated_at, UTC_TIMESTAMP() "
                "FROM jobs WHERE id = :id"
            ),
            {"id": job_id},
        ).one()
    for value in (available_at, created_at, updated_at):
        assert value.tzinfo is None
        assert abs((value - utc_now).total_seconds()) <= 10


def test_mysql_attempt_budget_check_is_enforced(mysql_engine) -> None:
    with pytest.raises((IntegrityError, OperationalError)) as exc_info:
        _insert_direct(
            mysql_engine,
            _executable_values(
                "repo-snapshot:mysql-bad-budget",
                attempts=2,
                max_attempts=1,
            ),
        )
    assert getattr(exc_info.value.orig, "args", (None,))[0] == 3819
    assert _count_key(mysql_engine, "repo-snapshot:mysql-bad-budget") == 0


def test_mysql_structured_error_classification(mysql_engine) -> None:
    key = "repo-snapshot:mysql-structured"
    values = _executable_values(key)
    _insert_direct(mysql_engine, values)

    with _session_factory(mysql_engine)() as session:
        with pytest.raises(IntegrityError) as duplicate:
            _insert_direct(mysql_engine, {**values, "id": str(uuid4())})
        assert (
            job_enqueue_service._is_idempotency_key_conflict(duplicate.value, session)
            is True
        )

        with pytest.raises(IntegrityError) as primary:
            _insert_direct(
                mysql_engine,
                {**_executable_values("repo-snapshot:mysql-other"), "id": values["id"]},
            )
        assert (
            job_enqueue_service._is_idempotency_key_conflict(primary.value, session)
            is False
        )

        with pytest.raises((IntegrityError, OperationalError)) as check:
            _insert_direct(
                mysql_engine,
                _executable_values("repo-snapshot:mysql-check", max_attempts=0),
            )
        assert getattr(check.value.orig, "args", (None,))[0] == 3819
        assert (
            job_enqueue_service._is_idempotency_key_conflict(check.value, session)
            is False
        )
