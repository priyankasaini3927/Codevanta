"""Focused unit tests for the caller-owned analysis_run orchestration service (M7)."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.exceptions import (
    AnalysisRunEnqueueInvariantError,
    JobEnqueueValidationError,
    JobIdempotencyConflictError,
)
from app.core.job_lifecycle import (
    JOB_KIND_EXECUTABLE,
    JOB_STATUS_CANCELLED,
    JOB_STATUS_EXHAUSTED,
    JOB_STATUS_FAILED,
    JOB_STATUS_QUEUED,
    JOB_STATUS_RUNNING,
    JOB_STATUS_SUCCEEDED,
    can_automatically_retry,
)
from app.models.analysis_run import AnalysisRun
from app.models.job import Job
from app.services import analysis_run_enqueue_service as orchestration

REPO_ID = "11111111-1111-4111-8111-111111111111"
OTHER_REPO_ID = "22222222-2222-4222-8222-222222222222"
USER_ID = "33333333-3333-4333-8333-333333333333"
OTHER_USER_ID = "44444444-4444-4444-8444-444444444444"
COMMIT_SHA = "a" * 40
OTHER_COMMIT_SHA = "b" * 40
IDEMPOTENCY_KEY = "analysis-run:test-key-1"


@pytest.fixture
def tx_events() -> list[str]:
    return []


@pytest.fixture
def engine(tx_events: list[str]):
    db_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    # Use explicit BEGIN so SQLite SAVEPOINT/RELEASE stays nested in the
    # caller-owned transaction instead of committing it implicitly.
    @event.listens_for(db_engine, "connect")
    def _disable_pysqlite_implicit_begin(dbapi_connection, _connection_record):
        dbapi_connection.isolation_level = None

    @event.listens_for(db_engine, "begin")
    def _emit_explicit_begin(connection):
        connection.exec_driver_sql("BEGIN")

    for name in (
        "savepoint",
        "release_savepoint",
        "rollback_savepoint",
        "commit",
        "rollback",
    ):
        event.listen(
            db_engine, name, lambda conn, *a, _n=name, **k: tx_events.append(_n)
        )

    Job.__table__.create(db_engine)
    AnalysisRun.__table__.create(db_engine)
    try:
        yield db_engine
    finally:
        db_engine.dispose()


@pytest.fixture
def db(engine) -> Session:
    session = sessionmaker(
        bind=engine,
        autoflush=False,
        expire_on_commit=False,
    )()
    try:
        yield session
    finally:
        session.close()


def _call(
    db: Session,
    *,
    repository_id: str = REPO_ID,
    user_id: str = USER_ID,
    commit_sha: str = COMMIT_SHA,
    idempotency_key: str = IDEMPOTENCY_KEY,
    max_attempts: int = 3,
    trigger_type: str = orchestration.ANALYSIS_RUN_TRIGGER_MANUAL,
) -> Job:
    return orchestration.enqueue_analysis_run(
        db,
        repository_id=repository_id,
        user_id=user_id,
        commit_sha=commit_sha,
        idempotency_key=idempotency_key,
        max_attempts=max_attempts,
        trigger_type=trigger_type,
    )


def _seed_job(
    db: Session,
    *,
    status: str = JOB_STATUS_QUEUED,
    attempts: int = 0,
    max_attempts: int = 3,
    idempotency_key: str = IDEMPOTENCY_KEY,
    repository_id: str = REPO_ID,
    user_id: str = USER_ID,
    commit_sha: str = COMMIT_SHA,
) -> Job:
    job = Job(
        id=str(uuid4()),
        job_kind=JOB_KIND_EXECUTABLE,
        job_type="analysis_run",
        payload={
            "repository_id": repository_id,
            "user_id": user_id,
            "commit_sha": commit_sha,
        },
        status=status,
        attempts=attempts,
        max_attempts=max_attempts,
        available_at=datetime.now(UTC).replace(tzinfo=None),
        idempotency_key=idempotency_key,
    )
    db.add(job)
    db.commit()
    return job


def _seed_analysis_run(
    db: Session,
    job: Job,
    *,
    status: str,
    repository_id: str = REPO_ID,
    commit_sha: str = COMMIT_SHA,
    trigger_type: str = orchestration.ANALYSIS_RUN_TRIGGER_MANUAL,
) -> AnalysisRun:
    run = AnalysisRun(
        id=str(uuid4()),
        job_id=job.id,
        repository_id=repository_id,
        commit_sha=commit_sha,
        status=status,
        trigger_type=trigger_type,
        started_at=None,
        completed_at=None,
        error_message=None,
    )
    db.add(run)
    db.commit()
    return run


def _runs(db: Session) -> list[AnalysisRun]:
    return list(db.scalars(select(AnalysisRun)).all())


def _jobs(db: Session) -> list[Job]:
    return list(db.scalars(select(Job)).all())


def _row_signature(run: AnalysisRun) -> tuple[object, ...]:
    return (
        run.id,
        run.job_id,
        run.repository_id,
        run.commit_sha,
        run.status,
        run.trigger_type,
        run.started_at,
        run.completed_at,
        run.error_message,
        run.created_at,
    )


def _spy_insert(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, object]]:
    inserts: list[dict[str, object]] = []
    real_insert = orchestration._insert_queued_analysis_run

    def _counting_insert(db: Session, **kwargs: object) -> AnalysisRun:
        inserts.append(kwargs)
        return real_insert(db, **kwargs)

    monkeypatch.setattr(orchestration, "_insert_queued_analysis_run", _counting_insert)
    return inserts


# --- 1. New executable Job + queued AnalysisRun creation ---


def test_new_request_creates_executable_job_and_queued_analysis_run(
    db: Session,
    engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inserts = _spy_insert(monkeypatch)

    job = _call(db)

    assert job.job_kind == JOB_KIND_EXECUTABLE
    assert job.job_type == "analysis_run"
    assert job.status == JOB_STATUS_QUEUED
    assert job.attempts == 0
    assert job.max_attempts == 3
    assert job.idempotency_key == IDEMPOTENCY_KEY
    assert job.payload == {
        "repository_id": REPO_ID,
        "user_id": USER_ID,
        "commit_sha": COMMIT_SHA,
    }
    assert len(_jobs(db)) == 1
    assert len(inserts) == 1

    runs = _runs(db)
    assert len(runs) == 1
    run = runs[0]
    assert run.job_id == job.id
    assert run.repository_id == REPO_ID
    assert run.commit_sha == COMMIT_SHA
    assert run.status == orchestration.ANALYSIS_RUN_STATUS_QUEUED
    assert run.trigger_type == orchestration.ANALYSIS_RUN_TRIGGER_MANUAL
    assert run.started_at is None
    assert run.completed_at is None
    assert run.error_message is None

    db.commit()
    with sessionmaker(bind=engine, expire_on_commit=False)() as fresh:
        assert len(list(fresh.scalars(select(Job)).all())) == 1
        stored = list(fresh.scalars(select(AnalysisRun)).all())
    assert len(stored) == 1
    assert stored[0].job_id == job.id
    assert stored[0].status == orchestration.ANALYSIS_RUN_STATUS_QUEUED


def test_running_job_without_analysis_run_is_repaired(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = _seed_job(db, status=JOB_STATUS_RUNNING)
    inserts = _spy_insert(monkeypatch)

    returned = _call(db)

    assert returned.id == job.id
    assert returned.status == JOB_STATUS_RUNNING
    assert len(inserts) == 1
    runs = _runs(db)
    assert len(runs) == 1
    assert runs[0].job_id == job.id
    assert runs[0].status == orchestration.ANALYSIS_RUN_STATUS_QUEUED


# --- 2 & 3. Existing queued/terminal AnalysisRun preservation ---


def test_existing_queued_analysis_run_is_preserved_after_identity_validation(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = _seed_job(db)
    existing = _seed_analysis_run(db, job, status=orchestration.ANALYSIS_RUN_STATUS_QUEUED)
    before = _row_signature(existing)
    inserts = _spy_insert(monkeypatch)

    returned = _call(db)

    assert returned.id == job.id
    assert inserts == []
    runs = _runs(db)
    assert len(runs) == 1
    assert _row_signature(runs[0]) == before


@pytest.mark.parametrize(
    "status",
    [orchestration.ANALYSIS_RUN_STATUS_SUCCEEDED, orchestration.ANALYSIS_RUN_STATUS_FAILED],
)
def test_existing_matching_terminal_analysis_run_is_preserved(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    status: str,
) -> None:
    job = _seed_job(db)
    existing = _seed_analysis_run(db, job, status=status)
    before = _row_signature(existing)
    inserts = _spy_insert(monkeypatch)

    returned = _call(db)

    assert returned.id == job.id
    assert inserts == []
    runs = _runs(db)
    assert len(runs) == 1
    assert _row_signature(runs[0]) == before


# --- 4 & 5. Existing AnalysisRun identity mismatch fails safely ---


def test_existing_analysis_run_with_mismatched_repository_identity_fails_safely(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = _seed_job(db)
    existing = _seed_analysis_run(
        db,
        job,
        status=orchestration.ANALYSIS_RUN_STATUS_QUEUED,
        repository_id=OTHER_REPO_ID,
    )
    before = _row_signature(existing)
    inserts = _spy_insert(monkeypatch)

    with pytest.raises(AnalysisRunEnqueueInvariantError):
        _call(db)

    assert inserts == []
    assert db.in_transaction()
    runs = _runs(db)
    assert len(runs) == 1
    assert _row_signature(runs[0]) == before


def test_existing_analysis_run_with_mismatched_commit_sha_fails_safely(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = _seed_job(db)
    existing = _seed_analysis_run(
        db,
        job,
        status=orchestration.ANALYSIS_RUN_STATUS_QUEUED,
        commit_sha=OTHER_COMMIT_SHA,
    )
    before = _row_signature(existing)
    inserts = _spy_insert(monkeypatch)

    with pytest.raises(AnalysisRunEnqueueInvariantError):
        _call(db)

    assert inserts == []
    assert db.in_transaction()
    runs = _runs(db)
    assert len(runs) == 1
    assert _row_signature(runs[0]) == before


# --- 6 & 7. Terminal/cancelled Jobs without AnalysisRun do not repair ---


@pytest.mark.parametrize("job_status", [JOB_STATUS_SUCCEEDED, JOB_STATUS_EXHAUSTED])
def test_terminal_executable_job_without_analysis_run_does_not_create_queued_run(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    job_status: str,
) -> None:
    job = _seed_job(db, status=job_status)
    inserts = _spy_insert(monkeypatch)

    returned = _call(db)

    assert returned.id == job.id
    assert returned.status == job_status
    assert inserts == []
    assert _runs(db) == []


def test_cancelled_job_without_analysis_run_does_not_create_queued_run(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = _seed_job(db, status=JOB_STATUS_CANCELLED)
    inserts = _spy_insert(monkeypatch)

    returned = _call(db)

    assert returned.id == job.id
    assert returned.status == JOB_STATUS_CANCELLED
    assert inserts == []
    assert _runs(db) == []


# --- 8. Failed Job repair follows can_automatically_retry ---


@pytest.mark.parametrize(
    ("attempts", "max_attempts", "should_create"),
    [
        (0, 1, True),
        (0, 3, True),
        (1, 1, False),
        (2, 3, True),
        (3, 3, False),
    ],
)
def test_failed_job_repair_follows_can_automatically_retry(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    attempts: int,
    max_attempts: int,
    should_create: bool,
) -> None:
    job = _seed_job(
        db,
        status=JOB_STATUS_FAILED,
        attempts=attempts,
        max_attempts=max_attempts,
    )
    inserts = _spy_insert(monkeypatch)

    returned = _call(db)

    assert returned.id == job.id
    assert should_create == can_automatically_retry(attempts, max_attempts)
    assert len(inserts) == (1 if should_create else 0)
    runs = _runs(db)
    assert len(runs) == (1 if should_create else 0)
    if should_create:
        assert runs[0].job_id == job.id
        assert runs[0].status == orchestration.ANALYSIS_RUN_STATUS_QUEUED


# --- 9 & 10. Canonical Job idempotency ---


def test_duplicate_same_key_same_payload_returns_existing_job_with_one_analysis_run(
    db: Session,
    engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inserts = _spy_insert(monkeypatch)

    first = _call(db)
    db.commit()
    second = _call(db)

    assert second.id == first.id
    assert len(_jobs(db)) == 1
    assert len(inserts) == 1
    runs = _runs(db)
    assert len(runs) == 1
    assert runs[0].job_id == first.id

    db.commit()
    with sessionmaker(bind=engine, expire_on_commit=False)() as fresh:
        assert len(list(fresh.scalars(select(Job)).all())) == 1
        assert len(list(fresh.scalars(select(AnalysisRun)).all())) == 1


@pytest.mark.parametrize(
    "overrides",
    [
        {"commit_sha": OTHER_COMMIT_SHA},
        {"user_id": OTHER_USER_ID},
    ],
)
def test_same_key_different_payload_propagates_idempotency_conflict(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    overrides: dict[str, str],
) -> None:
    first = _call(db)
    db.commit()
    before = _row_signature(_runs(db)[0])
    inserts = _spy_insert(monkeypatch)

    with pytest.raises(JobIdempotencyConflictError):
        _call(db, **overrides)

    assert inserts == []
    assert db.in_transaction()
    jobs = _jobs(db)
    assert len(jobs) == 1
    assert jobs[0].id == first.id
    runs = _runs(db)
    assert len(runs) == 1
    assert _row_signature(runs[0]) == before


# --- 11. Trigger type validation ---


@pytest.mark.parametrize(
    "trigger_type",
    [
        "MANUAL",
        "manual ",
        "manual_extra",
        "webhook",
        "",
        None,
        123,
        "manual" + "x" * 100,
    ],
)
def test_invalid_trigger_type_fails_validation_without_persisting(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    trigger_type: object,
) -> None:
    inserts = _spy_insert(monkeypatch)
    db.connection()  # caller opens its own transaction before validation

    with pytest.raises(JobEnqueueValidationError):
        _call(db, trigger_type=trigger_type)  # type: ignore[arg-type]

    assert inserts == []
    assert db.in_transaction()
    assert _jobs(db) == []
    assert _runs(db) == []


# --- 12. Caller-owned transaction semantics ---


def test_service_preserves_caller_owned_transaction_without_commit_rollback_or_close(
    db: Session,
    engine,
    tx_events: list[str],
) -> None:
    events_before = list(tx_events)
    with (
        patch.object(db, "commit", side_effect=AssertionError("service called commit")),
        patch.object(db, "rollback", side_effect=AssertionError("service called rollback")),
        patch.object(db, "close", side_effect=AssertionError("service called close")),
    ):
        job = _call(db)
        assert db.in_transaction()
        assert inspect(job).session is db
        assert len(list(db.scalars(select(Job)).all())) == 1
        assert len(list(db.scalars(select(AnalysisRun)).all())) == 1

    events_during_call = tx_events[len(events_before) :]
    assert "commit" not in events_during_call
    assert "rollback" not in events_during_call
    assert db.in_transaction()

    # Caller-controlled rollback discards both rows together.
    db.rollback()
    with sessionmaker(bind=engine, expire_on_commit=False)() as fresh:
        assert list(fresh.scalars(select(Job)).all()) == []
        assert list(fresh.scalars(select(AnalysisRun)).all()) == []


# --- 13. SAVEPOINT conflict recovery validates winner without blind reinsertion ---


@pytest.mark.parametrize(
    "winner_status",
    [
        orchestration.ANALYSIS_RUN_STATUS_QUEUED,
        orchestration.ANALYSIS_RUN_STATUS_SUCCEEDED,
        orchestration.ANALYSIS_RUN_STATUS_FAILED,
    ],
)
def test_savepoint_conflict_recovery_validates_winner_without_blind_reinsertion(
    db: Session,
    tx_events: list[str],
    monkeypatch: pytest.MonkeyPatch,
    winner_status: str,
) -> None:
    job = _seed_job(db)
    winner = _seed_analysis_run(db, job, status=winner_status)
    before = _row_signature(winner)
    inserts = _spy_insert(monkeypatch)
    real_load = orchestration._load_analysis_run_by_job_id
    calls: list[dict[str, object]] = []
    bypass_first = True

    def _stale_then_locking_read(
        session: Session,
        job_id: str,
        *,
        for_update: bool = False,
    ) -> AnalysisRun | None:
        nonlocal bypass_first
        calls.append({"job_id": job_id, "for_update": for_update})
        if bypass_first:
            bypass_first = False
            return None
        return real_load(session, job_id, for_update=for_update)

    monkeypatch.setattr(orchestration, "_load_analysis_run_by_job_id", _stale_then_locking_read)

    returned_job = _call(db)

    assert returned_job.id == job.id
    assert len(inserts) == 1  # one attempted insert, never a blind reinsert
    assert len(calls) == 2
    assert calls[1] == {"job_id": job.id, "for_update": True}
    assert "savepoint" in tx_events
    assert "rollback_savepoint" in tx_events
    assert db.in_transaction()
    runs = _runs(db)
    assert len(runs) == 1
    assert _row_signature(runs[0]) == before


def test_non_job_id_integrity_error_is_not_treated_as_conflict_recovery(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _raise_unrelated_integrity_error(db: Session, **kwargs: object) -> AnalysisRun:
        raise IntegrityError(
            "INSERT INTO analysis_runs",
            {},
            sqlite3.IntegrityError("NOT NULL constraint failed: analysis_runs.commit_sha"),
        )

    monkeypatch.setattr(
        orchestration, "_insert_queued_analysis_run", _raise_unrelated_integrity_error
    )
    loads: list[dict[str, object]] = []
    real_load = orchestration._load_analysis_run_by_job_id

    def _counting_load(
        session: Session,
        job_id: str,
        *,
        for_update: bool = False,
    ) -> AnalysisRun | None:
        loads.append({"job_id": job_id, "for_update": for_update})
        return real_load(session, job_id, for_update=for_update)

    monkeypatch.setattr(orchestration, "_load_analysis_run_by_job_id", _counting_load)

    with pytest.raises(IntegrityError):
        _call(db)

    assert len(loads) == 1  # only the initial read; no recovery attempted
    assert db.in_transaction()
    assert _runs(db) == []


# --- 14. Missing or invalid locking-read winner fails safely ---


def test_missing_locking_read_winner_fails_safely_without_blind_reinsertion(
    db: Session,
    tx_events: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = _seed_job(db)
    winner = _seed_analysis_run(
        db, job, status=orchestration.ANALYSIS_RUN_STATUS_SUCCEEDED
    )
    before = _row_signature(winner)
    inserts = _spy_insert(monkeypatch)
    calls: list[bool] = []

    def _missing_winner(
        session: Session,
        job_id: str,
        *,
        for_update: bool = False,
    ) -> AnalysisRun | None:
        calls.append(for_update)
        return None

    monkeypatch.setattr(orchestration, "_load_analysis_run_by_job_id", _missing_winner)

    with pytest.raises(AnalysisRunEnqueueInvariantError):
        _call(db)

    assert calls == [False, True]
    assert len(inserts) == 1  # no blind reinsertion after failed recovery
    assert "rollback_savepoint" in tx_events
    assert db.in_transaction()
    runs = _runs(db)
    assert len(runs) == 1
    assert _row_signature(runs[0]) == before


@pytest.mark.parametrize(
    "winner_overrides",
    [
        {"status": "running"},
        {"repository_id": OTHER_REPO_ID},
        {"commit_sha": OTHER_COMMIT_SHA},
    ],
)
def test_invalid_locking_read_winner_fails_safely_without_overwrite(
    db: Session,
    tx_events: list[str],
    monkeypatch: pytest.MonkeyPatch,
    winner_overrides: dict[str, str],
) -> None:
    job = _seed_job(db)
    winner = _seed_analysis_run(
        db,
        job,
        **{"status": orchestration.ANALYSIS_RUN_STATUS_SUCCEEDED, **winner_overrides},
    )
    before = _row_signature(winner)
    inserts = _spy_insert(monkeypatch)
    real_load = orchestration._load_analysis_run_by_job_id
    bypass_first = True

    def _stale_then_locking_read(
        session: Session,
        job_id: str,
        *,
        for_update: bool = False,
    ) -> AnalysisRun | None:
        nonlocal bypass_first
        if bypass_first:
            bypass_first = False
            return None
        return real_load(session, job_id, for_update=for_update)

    monkeypatch.setattr(orchestration, "_load_analysis_run_by_job_id", _stale_then_locking_read)

    with pytest.raises(AnalysisRunEnqueueInvariantError):
        _call(db)

    assert len(inserts) == 1
    assert "rollback_savepoint" in tx_events
    assert db.in_transaction()
    runs = _runs(db)
    assert len(runs) == 1
    assert _row_signature(runs[0]) == before
