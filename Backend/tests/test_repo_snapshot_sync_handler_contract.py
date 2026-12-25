"""Conformance tests for the repo_snapshot_sync handler contract.

These tests exercise only interfaces and behavior that exist in the current
codebase. They do not import or require any M3-M5 implementation, snapshot
persistence, Git ref validation, retrieval refactoring, or handler
registration. The payload baseline was updated to the M2 contract.
"""

from __future__ import annotations

import inspect
from datetime import UTC, datetime
from types import MappingProxyType
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.analysis_config import AnalysisLimits
from app.core.config import Settings
from app.core.exceptions import JobIdempotencyConflictError
from app.core.job_lifecycle import EXECUTABLE_JOB_TYPES
from app.models.job import Job
from app.schemas.job import AnalysisRunPayload, RepoSnapshotSyncPayload
from app.services.job_enqueue_service import (
    MAX_IDEMPOTENCY_KEY_LENGTH,
    enqueue_executable_job,
)
from app.services.repository_code_service import RepositoryCodeService
from app.worker.contracts import (
    _PAYLOAD_MODELS,
    ClaimedJob,
    JobExecutionContext,
    JobExecutionResult,
    JobFailureClass,
    JobOutcome,
)
from app.worker.errors import validate_error_code, validate_error_message
from app.worker.registry import HandlerRegistry, HandlerRegistryError

REPO_ID = "11111111-1111-4111-8111-111111111111"
REQUEST_ID = "22222222-2222-4222-8222-222222222222"
USER_ID = "33333333-3333-4333-8333-333333333333"
OTHER_USER_ID = "44444444-4444-4444-8444-444444444444"
UPPERCASE_REPO_ID = "AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA"
UPPERCASE_USER_ID = "BBBBBBBB-BBBB-4BBB-8BBB-BBBBBBBBBBBB"


def _payload(
    repository_id: str = REPO_ID,
    user_id: str = USER_ID,
) -> dict[str, str]:
    return {"repository_id": repository_id, "user_id": user_id}


# Proposed fixed safe vocabulary from the M1 contract document. These are
# validated against the existing worker error validators only; no handler code
# is required or imported.
PROPOSED_ERROR_CODES: tuple[str, ...] = (
    "repo_snapshot_access_denied",
    "repo_snapshot_owner_unavailable",
    "repo_snapshot_ref_unavailable",
    "repo_snapshot_too_large",
    "repo_snapshot_provider_unavailable",
    "repo_snapshot_store_unavailable",
)
PROPOSED_ERROR_MESSAGE = "Repository snapshot synchronization failed."


class _ConformingRepoHandler:
    """Structural stand-in; registry validation must never invoke run()."""

    job_type: str = "repo_snapshot_sync"

    def run(self, context: JobExecutionContext) -> JobExecutionResult:
        raise AssertionError("registry must never invoke handler.run")


class _MissingJobType:
    def run(self, context: JobExecutionContext) -> JobExecutionResult:
        raise AssertionError("registry must never invoke handler.run")


class _NonCallableRun:
    job_type: str = "repo_snapshot_sync"
    run = "not-callable"


def _claimed_job(payload: dict[str, object]) -> ClaimedJob:
    return ClaimedJob(
        job_id=str(uuid4()),
        job_type="repo_snapshot_sync",
        payload=payload,
        attempts=0,
        max_attempts=3,
        lease_token=str(uuid4()),
        lease_expires_at=datetime.now(UTC).replace(tzinfo=None),
    )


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

    Job.__table__.create(db_engine)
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


# --- HandlerRegistry / JobHandler structural contract ---


def test_registry_accepts_conforming_repo_snapshot_sync_handler() -> None:
    handler = _ConformingRepoHandler()
    registry = HandlerRegistry([handler])

    assert registry.get_handler("repo_snapshot_sync") is handler


@pytest.mark.parametrize(
    "candidate",
    [
        _ConformingRepoHandler,  # class, not instance
        _MissingJobType(),
        _NonCallableRun(),
        object(),
    ],
)
def test_registry_rejects_non_conforming_handlers(candidate: object) -> None:
    with pytest.raises(HandlerRegistryError):
        HandlerRegistry([candidate])  # type: ignore[list-item]


def test_registry_requires_exact_builtin_str_job_type() -> None:
    class _StrSubclass(str):
        pass

    class _SubclassTypeHandler:
        job_type = _StrSubclass("repo_snapshot_sync")

        def run(self, context: JobExecutionContext) -> JobExecutionResult:
            raise AssertionError("registry must never invoke handler.run")

    with pytest.raises(HandlerRegistryError):
        HandlerRegistry([_SubclassTypeHandler()])


# --- ClaimedJob / current payload contract ---


def test_claimed_job_accepts_current_canonical_payload() -> None:
    job = _claimed_job(_payload())

    assert job.job_type == "repo_snapshot_sync"
    assert job.payload == _payload()
    assert isinstance(job.payload, MappingProxyType)


@pytest.mark.parametrize(
    "payload",
    [
        _payload(repository_id=UPPERCASE_REPO_ID),
        _payload(repository_id="not-a-uuid"),
        {"repository_id": 123, "user_id": USER_ID},
        {"repository_id": REPO_ID, "user_id": UPPERCASE_USER_ID},
        {"repository_id": REPO_ID, "user_id": "not-a-uuid"},
        {"repository_id": REPO_ID, "user_id": 123},
        {"repository_id": REPO_ID},
        {**_payload(), "commit_sha": "a" * 40},
        {**_payload(), "request_id": REQUEST_ID},
        {},
    ],
)
def test_claimed_job_rejects_payloads_outside_current_contract(
    payload: dict[str, object],
) -> None:
    with pytest.raises(ValueError):
        _claimed_job(payload)


# --- JobExecutionContext / JobExecutionResult / error vocabulary ---


def test_execution_context_exposes_five_required_fields(
    test_settings: Settings,
) -> None:
    context = JobExecutionContext(
        job=_claimed_job(_payload()),
        worker_id="worker-1",
        settings=test_settings,
        clock=lambda: datetime.now(UTC).replace(tzinfo=None),
        session_factory=lambda: None,
    )

    assert set(JobExecutionContext.__dataclass_fields__) == {
        "job",
        "worker_id",
        "settings",
        "clock",
        "session_factory",
    }
    assert context.job.job_type == "repo_snapshot_sync"
    assert context.settings is test_settings


def test_execution_result_success_and_failure_invariants() -> None:
    succeeded = JobExecutionResult(outcome=JobOutcome.SUCCEEDED)
    assert succeeded.error_code is None
    assert succeeded.error_message is None
    assert succeeded.failure_class is None

    with pytest.raises(ValueError):
        JobExecutionResult(
            outcome=JobOutcome.SUCCEEDED, error_code="repo_snapshot_ref_unavailable"
        )
    with pytest.raises(ValueError):
        JobExecutionResult(
            outcome=JobOutcome.FAILED,
            failure_class=JobFailureClass.TERMINAL,
            error_code="repo_snapshot_ref_unavailable",
        )

    failed = JobExecutionResult(
        outcome=JobOutcome.FAILED,
        failure_class=JobFailureClass.RETRYABLE,
        error_code="repo_snapshot_provider_unavailable",
        error_message=PROPOSED_ERROR_MESSAGE,
    )
    assert failed.failure_class == JobFailureClass.RETRYABLE
    assert failed.error_code == "repo_snapshot_provider_unavailable"


@pytest.mark.parametrize("code", PROPOSED_ERROR_CODES)
def test_proposed_error_codes_and_message_pass_existing_validators(code: str) -> None:
    assert validate_error_code(code) == code
    assert validate_error_message(PROPOSED_ERROR_MESSAGE) == PROPOSED_ERROR_MESSAGE


def test_error_validators_reject_secret_material() -> None:
    with pytest.raises(ValueError):
        validate_error_message("ghp_abcdefghijklmnopqrstuvwxyz123456")


# --- Existing enqueue uniqueness contract and key compatibility ---


def test_current_enqueue_key_is_idempotent_and_rejects_payload_conflict(
    db: Session,
) -> None:
    payload = _payload()
    key = f"repo-snapshot:{REPO_ID}:{REQUEST_ID}"

    first = enqueue_executable_job(db, "repo_snapshot_sync", payload, key, 3)
    db.commit()
    same = enqueue_executable_job(db, "repo_snapshot_sync", payload, key, 3)

    assert same.id == first.id
    assert int(db.scalar(select(func.count()).select_from(Job)) or 0) == 1

    with pytest.raises(JobIdempotencyConflictError):
        enqueue_executable_job(
            db,
            "repo_snapshot_sync",
            _payload(user_id=OTHER_USER_ID),
            key,
            3,
        )


def test_enqueue_accepts_proposed_per_request_key_shape(db: Session) -> None:
    payload = _payload()
    first_key = f"repo-snapshot:{REPO_ID}:{REPO_ID}"
    second_key = f"repo-snapshot:{REPO_ID}:{REQUEST_ID}"

    assert len(first_key) <= MAX_IDEMPOTENCY_KEY_LENGTH
    assert len(second_key) <= MAX_IDEMPOTENCY_KEY_LENGTH

    first = enqueue_executable_job(db, "repo_snapshot_sync", payload, first_key, 3)
    db.commit()
    second = enqueue_executable_job(db, "repo_snapshot_sync", payload, second_key, 3)
    db.commit()
    retry = enqueue_executable_job(db, "repo_snapshot_sync", payload, second_key, 3)

    assert first.id != second.id
    assert retry.id == second.id
    assert int(db.scalar(select(func.count()).select_from(Job)) or 0) == 2


def test_proposed_key_shape_rejects_reused_request_with_different_payload(
    db: Session,
) -> None:
    key = f"repo-snapshot:{REPO_ID}:{REQUEST_ID}"
    enqueue_executable_job(db, "repo_snapshot_sync", _payload(), key, 3)
    db.commit()

    with pytest.raises(JobIdempotencyConflictError):
        enqueue_executable_job(
            db,
            "repo_snapshot_sync",
            _payload(user_id=OTHER_USER_ID),
            key,
            3,
        )


# --- Verified baseline invariants ---


def test_current_payload_and_lifecycle_baseline() -> None:
    assert set(RepoSnapshotSyncPayload.model_fields) == {"repository_id", "user_id"}
    assert set(AnalysisRunPayload.model_fields) == {
        "repository_id",
        "user_id",
        "commit_sha",
    }
    assert issubclass(AnalysisRunPayload, RepoSnapshotSyncPayload)
    assert _PAYLOAD_MODELS["repo_snapshot_sync"] is RepoSnapshotSyncPayload
    assert _PAYLOAD_MODELS["analysis_run"] is AnalysisRunPayload
    assert "repo_snapshot_sync" in EXECUTABLE_JOB_TYPES
    assert "analysis_run" in EXECUTABLE_JOB_TYPES
    assert "user_id" not in Job.__table__.columns


def test_retrieve_repository_code_signature_is_unchanged() -> None:
    parameters = list(
        inspect.signature(RepositoryCodeService.retrieve_repository_code).parameters
    )
    assert parameters == [
        "self",
        "user",
        "installation_id",
        "repository_id",
        "commit_sha",
    ]


def test_analysis_limits_baseline() -> None:
    limits = AnalysisLimits()
    assert limits.max_source_bytes == 1_000_000
    assert limits.max_source_chars == 1_000_000
    assert limits.max_source_lines == 50_000
    assert limits.max_files == 250
    assert limits.max_persisted_findings == 500
