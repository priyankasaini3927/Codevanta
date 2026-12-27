"""Focused tests for Day 9 / M3 owner-scoped analysis status lookup.

Exercises the database-only ``get_accessible_analysis_run_and_job`` query
against an in-memory SQLite schema with explicit transactions. Verifies that
access is scoped through ``UserInstallationAccess``, that executable
``analysis_run`` jobs are required, and that missing/inaccessible records are
indistinguishable. No API, GitHub, or external-service behavior is involved.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.job_lifecycle import (
    JOB_KIND_EXECUTABLE,
    JOB_STATUS_QUEUED,
    JOB_STATUS_SUCCEEDED,
)
from app.models.analysis_run import AnalysisRun
from app.models.github_installation import GitHubInstallation
from app.models.job import Job
from app.models.repository import Repository
from app.models.user import User
from app.models.user_installation_access import UserInstallationAccess
from app.services.analysis_status_service import get_accessible_analysis_run_and_job

OWNER_ID = "33333333-3333-4333-8333-333333333333"
OTHER_USER_ID = "44444444-4444-4444-8444-444444444444"
INSTALLATION_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
OTHER_INSTALLATION_ID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
REPO_ID = "11111111-1111-4111-8111-111111111111"
OTHER_REPO_ID = "22222222-2222-4222-8222-222222222222"
JOB_ID = "55555555-5555-4555-8555-555555555555"
UNRELATED_TYPE_JOB_ID = "66666666-6666-4666-8666-666666666666"
IDEMPOTENCY_KEY = "analysis-run:status-query"
COMMIT_SHA = "a" * 40


@pytest.fixture
def engine():
    db_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(db_engine, "connect")
    def _disable_pysqlite_implicit_begin(dbapi_connection, _connection_record):
        dbapi_connection.isolation_level = None

    @event.listens_for(db_engine, "begin")
    def _emit_explicit_begin(connection):
        connection.exec_driver_sql("BEGIN")

    for table in (
        User.__table__,
        GitHubInstallation.__table__,
        UserInstallationAccess.__table__,
        Repository.__table__,
        Job.__table__,
        AnalysisRun.__table__,
    ):
        table.create(db_engine)
    try:
        yield db_engine
    finally:
        db_engine.dispose()


@pytest.fixture
def session_factory(engine) -> Iterator[sessionmaker[Session]]:
    yield sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def _seed_base(session_factory: sessionmaker[Session]) -> None:
    with session_factory() as session, session.begin():
        session.add_all(
            [
                User(id=OWNER_ID, github_user_id=1, username="alice"),
                User(id=OTHER_USER_ID, github_user_id=2, username="bob"),
                GitHubInstallation(
                    id=INSTALLATION_ID,
                    installation_id=4242,
                    account_login="octo",
                    account_type="Organization",
                ),
                GitHubInstallation(
                    id=OTHER_INSTALLATION_ID,
                    installation_id=9009,
                    account_login="octo-other",
                    account_type="Organization",
                ),
                UserInstallationAccess(
                    id="access-owner",
                    user_id=OWNER_ID,
                    installation_id=INSTALLATION_ID,
                    access_role="owner",
                ),
                UserInstallationAccess(
                    id="access-other",
                    user_id=OTHER_USER_ID,
                    installation_id=OTHER_INSTALLATION_ID,
                    access_role="member",
                ),
                Repository(
                    id=REPO_ID,
                    installation_id=INSTALLATION_ID,
                    github_repo_id=5001,
                    name="demo",
                    full_name="octo/demo",
                    repo_url="https://github.com/octo/demo",
                    is_active=True,
                ),
                Repository(
                    id=OTHER_REPO_ID,
                    installation_id=OTHER_INSTALLATION_ID,
                    github_repo_id=5002,
                    name="other",
                    full_name="octo-other/other",
                    repo_url="https://github.com/octo-other/other",
                    is_active=True,
                ),
            ]
        )


def _add_job_and_run(
    session_factory: sessionmaker[Session],
    *,
    job_id: str,
    job_type: str = "analysis_run",
    repository_id: str = REPO_ID,
    null_run_job_id: bool = False,
    run_status: str = JOB_STATUS_QUEUED,
) -> tuple[AnalysisRun, Job]:
    with session_factory() as session, session.begin():
        job = Job(
            id=job_id,
            job_kind=JOB_KIND_EXECUTABLE,
            job_type=job_type,
            payload={
                "repository_id": repository_id,
                "user_id": OWNER_ID,
                "commit_sha": COMMIT_SHA,
            },
            status=JOB_STATUS_SUCCEEDED,
            attempts=1,
            max_attempts=3,
            available_at=datetime.now(UTC).replace(tzinfo=None),
            idempotency_key=f"{IDEMPOTENCY_KEY}:{job_id}",
        )
        run = AnalysisRun(
            id=str(uuid4()),
            job_id=None if null_run_job_id else job_id,
            repository_id=repository_id,
            commit_sha=COMMIT_SHA,
            status=run_status,
            trigger_type="manual",
            started_at=None,
            completed_at=None,
            error_message=None,
        )
        session.add_all([job, run])
    return run, job


def _owner(session_factory: sessionmaker[Session]) -> User:
    with session_factory() as session:
        user = session.scalar(select(User).where(User.id == OWNER_ID))
        assert user is not None
        return user


def _other_user(session_factory: sessionmaker[Session]) -> User:
    with session_factory() as session:
        user = session.scalar(select(User).where(User.id == OTHER_USER_ID))
        assert user is not None
        return user


def test_owner_retrieves_analysis_run_and_associated_job(
    session_factory: sessionmaker[Session],
) -> None:
    _seed_base(session_factory)
    expected_run, expected_job = _add_job_and_run(session_factory, job_id=JOB_ID)
    owner = _owner(session_factory)

    with session_factory() as session:
        result = get_accessible_analysis_run_and_job(
            session, user=owner, job_id=JOB_ID
        )

    assert result is not None
    run, job = result
    assert run.id == expected_run.id
    assert job.id == expected_job.id
    assert run.job_id == job.id == JOB_ID
    assert run.repository_id == REPO_ID
    assert run.commit_sha == COMMIT_SHA
    assert job.job_kind == JOB_KIND_EXECUTABLE
    assert job.job_type == "analysis_run"


def test_other_user_cannot_retrieve_analysis_run(
    session_factory: sessionmaker[Session],
) -> None:
    _seed_base(session_factory)
    _add_job_and_run(session_factory, job_id=JOB_ID)
    other = _other_user(session_factory)

    with session_factory() as session:
        assert (
            get_accessible_analysis_run_and_job(
                session, user=other, job_id=JOB_ID
            )
            is None
        )


def test_unknown_job_id_returns_none(
    session_factory: sessionmaker[Session],
) -> None:
    _seed_base(session_factory)
    _add_job_and_run(session_factory, job_id=JOB_ID)
    owner = _owner(session_factory)

    with session_factory() as session:
        assert (
            get_accessible_analysis_run_and_job(
                session, user=owner, job_id=str(uuid4())
            )
            is None
        )


def test_missing_and_inaccessible_records_are_indistinguishable(
    session_factory: sessionmaker[Session],
) -> None:
    _seed_base(session_factory)
    _add_job_and_run(session_factory, job_id=JOB_ID)
    owner = _owner(session_factory)
    other = _other_user(session_factory)

    with session_factory() as session:
        missing = get_accessible_analysis_run_and_job(
            session, user=owner, job_id=str(uuid4())
        )
        inaccessible = get_accessible_analysis_run_and_job(
            session, user=other, job_id=JOB_ID
        )

    assert missing is None
    assert inaccessible is None
    assert missing == inaccessible


def test_analysis_run_with_null_job_id_is_not_returned(
    session_factory: sessionmaker[Session],
) -> None:
    _seed_base(session_factory)
    _add_job_and_run(session_factory, job_id=JOB_ID)
    _add_job_and_run(session_factory, job_id=str(uuid4()), null_run_job_id=True)
    owner = _owner(session_factory)

    with session_factory() as session:
        assert (
            get_accessible_analysis_run_and_job(session, user=owner, job_id=JOB_ID)
            is not None
        )
        assert (
            get_accessible_analysis_run_and_job(session, user=owner, job_id=None)  # type: ignore[arg-type]
            is None
        )


def test_unrelated_executable_job_type_is_rejected(
    session_factory: sessionmaker[Session],
) -> None:
    _seed_base(session_factory)
    _add_job_and_run(
        session_factory,
        job_id=UNRELATED_TYPE_JOB_ID,
        job_type="repo_snapshot_sync",
    )
    owner = _owner(session_factory)

    with session_factory() as session:
        assert (
            get_accessible_analysis_run_and_job(
                session,
                user=owner,
                job_id=UNRELATED_TYPE_JOB_ID,
            )
            is None
        )


def test_ownership_is_filtered_through_installation_access_association(
    session_factory: sessionmaker[Session],
) -> None:
    _seed_base(session_factory)
    _add_job_and_run(session_factory, job_id=JOB_ID)

    # Grant the other user access to the installation that owns REPO_ID; the
    # same user and the same job must now become visible.
    with session_factory() as session, session.begin():
        session.add(
            UserInstallationAccess(
                id="access-other-to-owner-installation",
                user_id=OTHER_USER_ID,
                installation_id=INSTALLATION_ID,
                access_role="member",
            )
        )

    other = _other_user(session_factory)
    with session_factory() as session:
        result = get_accessible_analysis_run_and_job(
            session, user=other, job_id=JOB_ID
        )

    assert result is not None
    run, job = result
    assert run.job_id == job.id == JOB_ID


def test_query_uses_only_parameterized_select_statements(
    engine, session_factory: sessionmaker[Session],
) -> None:
    _seed_base(session_factory)
    _add_job_and_run(session_factory, job_id=JOB_ID)
    owner = _owner(session_factory)
    statements: list[str] = []

    @event.listens_for(engine, "before_cursor_execute")
    def _capture(_conn, _cursor, statement, parameters, *_args):
        sql = str(statement).strip()
        if sql.upper() == "BEGIN":
            return
        statements.append(sql)
        assert isinstance(parameters, (tuple, dict))

    try:
        with session_factory() as session:
            result = get_accessible_analysis_run_and_job(
                session, user=owner, job_id=JOB_ID
            )
    finally:
        event.remove(engine, "before_cursor_execute", _capture)

    assert result is not None
    assert statements
    assert len(statements) == 1
    assert statements[0].upper().startswith("SELECT")
    assert "user_installation_access" in statements[0]
    assert "analysis_runs" in statements[0]
    assert "jobs" in statements[0]
