"""Focused tests for executable job discovery."""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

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


def _ids(rows) -> list[str]:
    return [row.id for row in rows]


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
        idempotency_key=idempotency_key or f"disc-{job_id}",
    )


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
        idempotency_key=idempotency_key or f"marker-{job_id}",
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


def test_discover_returns_eligible_executable_jobs_with_correct_dto_fields(
    db: Session,
) -> None:
    job = _make_job(
        job_id="10000000-0000-4000-8000-000000000001",
        job_type="analysis_run",
        available_at=datetime(2026, 1, 1, 0, 0, 0),
        attempts=1,
        max_attempts=4,
    )
    db.add(job)
    db.commit()

    result = discover_executable_jobs(db, now=datetime(2026, 1, 1, 0, 0, 1))

    assert len(result) == 1
    dto = result[0]
    assert dto.id == "10000000-0000-4000-8000-000000000001"
    assert dto.job_type == "analysis_run"
    assert dto.available_at == datetime(2026, 1, 1, 0, 0, 0)
    assert dto.attempts == 1
    assert dto.max_attempts == 4
    assert tuple(dto.__dataclass_fields__) == (
        "id",
        "job_type",
        "available_at",
        "attempts",
        "max_attempts",
    )


def test_discover_orders_by_available_at_then_id(db: Session) -> None:
    db.add_all(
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
    db.commit()

    result = discover_executable_jobs(db, now=datetime(2026, 1, 1, 0, 1, 0))

    assert _ids(result) == [
        "10000000-0000-4000-8000-000000000001",
        "10000000-0000-4000-8000-000000000002",
        "10000000-0000-4000-8000-000000000003",
        "10000000-0000-4000-8000-000000000004",
    ]


def test_discover_time_eligibility_includes_before_and_equal_excludes_future(
    db: Session,
) -> None:
    now = datetime(2026, 1, 1, 12, 0, 0)
    db.add_all(
        [
            _make_job(
                job_id="10000000-0000-4000-8000-000000000001",
                available_at=datetime(2026, 1, 1, 11, 59, 59),
            ),
            _make_job(
                job_id="10000000-0000-4000-8000-000000000002",
                available_at=datetime(2026, 1, 1, 12, 0, 0),
            ),
            _make_job(
                job_id="10000000-0000-4000-8000-000000000003",
                available_at=datetime(2026, 1, 1, 12, 0, 1),
            ),
        ]
    )
    db.commit()

    result = discover_executable_jobs(db, now=now)

    assert _ids(result) == [
        "10000000-0000-4000-8000-000000000001",
        "10000000-0000-4000-8000-000000000002",
    ]


def test_discover_attempt_budget_eligibility_respects_limits_and_boundaries(
    db: Session,
) -> None:
    now = datetime(2026, 1, 1, 0, 0, 0)
    db.add_all(
        [
            _make_job(
                job_id="10000000-0000-4000-8000-000000000001",
                available_at=now,
                attempts=0,
                max_attempts=1,
            ),
            _make_job(
                job_id="10000000-0000-4000-8000-000000000002",
                available_at=now,
                attempts=1,
                max_attempts=1,
            ),
            _make_job(
                job_id="10000000-0000-4000-8000-000000000003",
                available_at=now,
                attempts=MAX_ATTEMPTS - 1,
                max_attempts=MAX_ATTEMPTS,
            ),
            _make_job(
                job_id="10000000-0000-4000-8000-000000000004",
                available_at=now,
                attempts=MAX_ATTEMPTS,
                max_attempts=MAX_ATTEMPTS,
            ),
        ]
    )
    db.commit()

    result = discover_executable_jobs(db, now=now)

    assert _ids(result) == [
        "10000000-0000-4000-8000-000000000001",
        "10000000-0000-4000-8000-000000000003",
    ]


def test_discover_job_type_filtering_returns_all_or_only_selected_type(
    db: Session,
) -> None:
    now = datetime(2026, 1, 1, 0, 0, 0)
    db.add_all(
        [
            _make_job(
                job_id="10000000-0000-4000-8000-000000000001",
                job_type="analysis_run",
                available_at=now,
            ),
            _make_job(
                job_id="10000000-0000-4000-8000-000000000002",
                job_type="repo_snapshot_sync",
                available_at=now,
            ),
        ]
    )
    db.commit()

    all_types = discover_executable_jobs(db, now=now)
    only_repo = discover_executable_jobs(db, now=now, job_type="repo_snapshot_sync")
    only_analysis = discover_executable_jobs(db, now=now, job_type="analysis_run")

    assert _ids(all_types) == [
        "10000000-0000-4000-8000-000000000001",
        "10000000-0000-4000-8000-000000000002",
    ]
    assert _ids(only_repo) == ["10000000-0000-4000-8000-000000000002"]
    assert _ids(only_analysis) == ["10000000-0000-4000-8000-000000000001"]


def test_discover_job_type_filter_does_not_bypass_other_predicates(
    db: Session,
) -> None:
    now = datetime(2026, 1, 1, 0, 0, 0)
    db.add_all(
        [
            _make_job(
                job_id="10000000-0000-4000-8000-000000000001",
                job_type="repo_snapshot_sync",
                status="queued",
                available_at=now,
                attempts=0,
                max_attempts=3,
            ),
            _make_job(
                job_id="10000000-0000-4000-8000-000000000002",
                job_type="repo_snapshot_sync",
                status="running",
                available_at=now,
            ),
            _make_job(
                job_id="10000000-0000-4000-8000-000000000003",
                job_type="repo_snapshot_sync",
                status="queued",
                available_at=datetime(2026, 1, 1, 0, 0, 1),
            ),
            _make_job(
                job_id="10000000-0000-4000-8000-000000000004",
                job_type="repo_snapshot_sync",
                status="queued",
                available_at=now,
                attempts=3,
                max_attempts=3,
            ),
            _make_job(
                job_id="10000000-0000-4000-8000-000000000005",
                job_type="analysis_run",
                status="queued",
                available_at=now,
            ),
        ]
    )
    db.commit()

    result = discover_executable_jobs(db, now=now, job_type="repo_snapshot_sync")

    assert _ids(result) == ["10000000-0000-4000-8000-000000000001"]


def test_discover_default_limit_returns_no_more_than_10(db: Session) -> None:
    now = datetime(2026, 1, 1, 0, 1, 0)
    for i in range(12):
        db.add(
            _make_job(
                job_id=f"10000000-0000-4000-8000-{i:012d}",
                available_at=datetime(2026, 1, 1, 0, 0, i),
            )
        )
    db.commit()

    result = discover_executable_jobs(db, now=now)

    assert len(result) == 10
    assert _ids(result) == [f"10000000-0000-4000-8000-{i:012d}" for i in range(10)]


def test_discover_explicit_limit_bounds_results(db: Session) -> None:
    now = datetime(2026, 1, 1, 0, 1, 0)
    for i in range(5):
        db.add(
            _make_job(
                job_id=f"20000000-0000-4000-8000-{i:012d}",
                available_at=datetime(2026, 1, 1, 0, 0, i),
            )
        )
    db.commit()

    result = discover_executable_jobs(db, now=now, limit=2)

    assert _ids(result) == [
        "20000000-0000-4000-8000-000000000000",
        "20000000-0000-4000-8000-000000000001",
    ]


def test_discover_max_limit_100_is_respected(db: Session) -> None:
    now = datetime(2026, 1, 1, 0, 0, 0)
    for i in range(101):
        db.add(
            _make_job(
                job_id=f"30000000-0000-4000-8000-{i:012d}",
                available_at=datetime(2026, 1, 1, 0, 0, 0),
                idempotency_key=f"limit-100-{i}",
            )
        )
    db.commit()

    result = discover_executable_jobs(db, now=now, limit=100)

    assert len(result) == 100
    assert result[0].id == "30000000-0000-4000-8000-000000000000"
    assert result[-1].id == "30000000-0000-4000-8000-000000000099"


def test_discover_is_read_only_and_does_not_mutate_persisted_jobs(db: Session) -> None:
    now = datetime(2026, 1, 1, 0, 0, 0)
    job = _make_job(
        job_id="40000000-0000-4000-8000-000000000001",
        job_type="repo_snapshot_sync",
        available_at=now,
        attempts=1,
        max_attempts=3,
    )
    db.add(job)
    db.commit()
    db.expire_all()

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
        result = discover_executable_jobs(db, now=now, job_type="repo_snapshot_sync")
    finally:
        db.close = original_close  # type: ignore[method-assign]
        db.commit = original_commit  # type: ignore[method-assign]
        db.rollback = original_rollback  # type: ignore[method-assign]
        db.flush = original_flush  # type: ignore[method-assign]

    assert len(result) == 1
    assert called == []

    db.expire_all()
    persisted = db.get(Job, "40000000-0000-4000-8000-000000000001")
    assert persisted is not None
    assert persisted.status == "queued"
    assert persisted.attempts == 1
    assert persisted.max_attempts == 3
    assert persisted.available_at == now
    assert persisted.lease_token is None
    assert persisted.lease_expires_at is None
    assert persisted.locked_at is None
    assert persisted.locked_by is None
    assert persisted.started_at is None
    assert persisted.completed_at is None
    assert persisted.worker_heartbeat_at is None
    assert persisted.last_error is None
    assert persisted.error_code is None


def test_discover_excludes_valid_marker_jobs(db: Session) -> None:
    now = datetime(2026, 1, 1, 0, 0, 0)
    db.add_all(
        [
            _make_marker_job(
                job_id="50000000-0000-4000-8000-000000000001",
                job_type=MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY,
                available_at=now,
                idempotency_key="github-webhook:delivery-1",
            ),
            _make_marker_job(
                job_id="50000000-0000-4000-8000-000000000002",
                job_type=MARKER_JOB_TYPE_GITHUB_INSTALLATION_CLAIM,
                available_at=now,
                idempotency_key="github-installation-claim:42",
            ),
            _make_job(
                job_id="50000000-0000-4000-8000-000000000003",
                job_type="repo_snapshot_sync",
                available_at=now,
            ),
        ]
    )
    db.commit()

    result = discover_executable_jobs(db, now=now)

    assert _ids(result) == ["50000000-0000-4000-8000-000000000003"]


def test_discover_excludes_non_queued_executable_statuses(db: Session) -> None:
    now = datetime(2026, 1, 1, 0, 0, 0)
    ineligible_statuses = [
        JOB_STATUS_RUNNING,
        JOB_STATUS_SUCCEEDED,
        JOB_STATUS_FAILED,
        JOB_STATUS_CANCELLED,
        JOB_STATUS_EXHAUSTED,
    ]
    for index, status in enumerate(ineligible_statuses, start=1):
        db.add(
            _make_job(
                job_id=f"60000000-0000-4000-8000-{index:012d}",
                status=status,
                available_at=now,
            )
        )
    db.add(
        _make_job(
            job_id="60000000-0000-4000-8000-000000000099",
            status="queued",
            available_at=now,
        )
    )
    db.commit()

    result = discover_executable_jobs(db, now=now)

    assert _ids(result) == ["60000000-0000-4000-8000-000000000099"]


def test_discover_excludes_exhausted_attempt_budget(db: Session) -> None:
    now = datetime(2026, 1, 1, 0, 0, 0)
    db.add_all(
        [
            _make_job(
                job_id="70000000-0000-4000-8000-000000000001",
                available_at=now,
                attempts=3,
                max_attempts=3,
            ),
            _make_job(
                job_id="70000000-0000-4000-8000-000000000002",
                available_at=now,
                attempts=2,
                max_attempts=3,
            ),
        ]
    )
    db.commit()

    result = discover_executable_jobs(db, now=now)

    assert _ids(result) == ["70000000-0000-4000-8000-000000000002"]


def test_discover_excludes_future_scheduled_jobs(db: Session) -> None:
    now = datetime(2026, 1, 1, 0, 0, 0)
    db.add_all(
        [
            _make_job(
                job_id="80000000-0000-4000-8000-000000000001",
                available_at=datetime(2026, 1, 1, 0, 0, 1),
            ),
            _make_job(
                job_id="80000000-0000-4000-8000-000000000002",
                available_at=now,
            ),
        ]
    )
    db.commit()

    result = discover_executable_jobs(db, now=now)

    assert _ids(result) == ["80000000-0000-4000-8000-000000000002"]


def test_discover_excludes_markers_even_when_other_fields_resemble_eligible_jobs(
    db: Session,
) -> None:
    now = datetime(2026, 1, 1, 0, 0, 0)
    # Markers must remain valid marker rows (kind/type/status contract), but
    # their timestamps/attempt budget can otherwise look eligible.
    db.add(
        _make_marker_job(
            job_id="90000000-0000-4000-8000-000000000001",
            job_type=MARKER_JOB_TYPE_GITHUB_WEBHOOK_DELIVERY,
            available_at=now,
            attempts=0,
            max_attempts=3,
            idempotency_key="github-webhook:delivery-lookalike",
        )
    )
    db.add(
        _make_job(
            job_id="90000000-0000-4000-8000-000000000002",
            available_at=now,
        )
    )
    db.commit()

    result = discover_executable_jobs(db, now=now)

    assert _ids(result) == ["90000000-0000-4000-8000-000000000002"]
