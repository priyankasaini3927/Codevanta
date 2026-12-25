from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy.exc import SQLAlchemyError

from app.services.repository_snapshot_store import (
    RepositorySnapshotInvalidError,
    RepositorySnapshotTooLargeError,
)
from app.worker import repo_snapshot_sync_handler as handler_module
from app.worker.contracts import (
    ClaimedJob,
    JobExecutionContext,
    JobOutcome,
)
from app.worker.errors import RetryableJobError, TerminalJobError

REPO_ID = "11111111-1111-4111-8111-111111111111"
USER_ID = "33333333-3333-4333-8333-333333333333"
COMMIT_SHA = "a" * 40


class FakeSession:
    def __init__(self):
        self.committed = False
        self.rolled_back = False
        self.closed = False

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


def make_context(test_settings, session):
    job = ClaimedJob(
        job_id=str(uuid4()),
        job_type="repo_snapshot_sync",
        payload={
            "repository_id": REPO_ID,
            "user_id": USER_ID,
        },
        attempts=0,
        max_attempts=3,
        lease_token=str(uuid4()),
        lease_expires_at=datetime.now(UTC).replace(tzinfo=None),
    )

    return JobExecutionContext(
        job=job,
        worker_id="test-worker",
        settings=test_settings,
        clock=lambda: datetime.now(UTC).replace(tzinfo=None),
        session_factory=lambda: session,
    )


def make_retrieval_context():
    return SimpleNamespace(
        installation_api_id=777,
        repository_id=REPO_ID,
        github_repo_id=12345,
        repository_name="demo",
        repository_full_name="octo/demo",
        default_branch="main",
    )


def make_snapshot():
    return SimpleNamespace(
        repository_id=REPO_ID,
        github_repo_id=12345,
        repository_name="demo",
        repository_full_name="octo/demo",
        commit_sha=COMMIT_SHA,
    )


@pytest.fixture
def setup_handler(monkeypatch):
    session = FakeSession()
    retrieval_context = make_retrieval_context()
    snapshot = make_snapshot()
    api_client = object()

    monkeypatch.setattr(
        handler_module,
        "GitHubApiClient",
        lambda settings: api_client,
    )

    monkeypatch.setattr(
        handler_module,
        "capture_repository_retrieval_context",
        lambda **kwargs: retrieval_context,
    )

    monkeypatch.setattr(
        handler_module,
        "resolve_repository_default_branch_head",
        lambda **kwargs: COMMIT_SHA,
    )

    monkeypatch.setattr(
        handler_module.RepositoryCodeService,
        "retrieve_repository_code_for_context",
        lambda *args, **kwargs: snapshot,
    )

    saved = []

    def fake_save(db_session, received_snapshot):
        saved.append((db_session, received_snapshot))

    monkeypatch.setattr(handler_module, "save_if_absent", fake_save)

    return SimpleNamespace(
        session=session,
        retrieval_context=retrieval_context,
        snapshot=snapshot,
        api_client=api_client,
        saved=saved,
    )


def test_handler_successfully_retrieves_and_persists_snapshot(
    test_settings,
    setup_handler,
):
    context = make_context(test_settings, setup_handler.session)

    result = handler_module.RepoSnapshotSyncHandler().run(context)

    assert result.outcome == JobOutcome.SUCCEEDED
    assert setup_handler.session.committed is True
    assert setup_handler.session.closed is True
    assert setup_handler.session.rolled_back is False

    assert len(setup_handler.saved) == 1
    saved_session, saved_snapshot = setup_handler.saved[0]

    assert saved_session is setup_handler.session
    assert saved_snapshot is setup_handler.snapshot


def test_handler_passes_through_terminal_access_failure(
    test_settings,
    setup_handler,
    monkeypatch,
):
    expected = TerminalJobError(
        "Repository snapshot synchronization failed.",
        code="repo_snapshot_access_denied",
    )

    def reject_access(**kwargs):
        raise expected

    monkeypatch.setattr(
        handler_module,
        "capture_repository_retrieval_context",
        reject_access,
    )

    context = make_context(test_settings, setup_handler.session)

    with pytest.raises(TerminalJobError) as exc_info:
        handler_module.RepoSnapshotSyncHandler().run(context)

    assert exc_info.value is expected
    assert setup_handler.session.committed is False
    assert setup_handler.saved == []


def test_handler_classifies_database_store_failure_as_retryable(
    test_settings,
    setup_handler,
    monkeypatch,
):
    def fail_save(*args, **kwargs):
        raise SQLAlchemyError("database unavailable")

    monkeypatch.setattr(handler_module, "save_if_absent", fail_save)

    context = make_context(test_settings, setup_handler.session)

    with pytest.raises(RetryableJobError) as exc_info:
        handler_module.RepoSnapshotSyncHandler().run(context)

    assert exc_info.value.code == "repo_snapshot_store_unavailable"
    assert setup_handler.session.rolled_back is True
    assert setup_handler.session.closed is True


@pytest.mark.parametrize(
    ("error_type", "expected_code"),
    [
        (
            RepositorySnapshotTooLargeError,
            "repo_snapshot_too_large",
        ),
        (
            RepositorySnapshotInvalidError,
            "repo_snapshot_invalid",
        ),
    ],
)
def test_handler_classifies_invalid_or_oversized_snapshot_as_terminal(
    test_settings,
    setup_handler,
    monkeypatch,
    error_type,
    expected_code,
):
    def fail_save(*args, **kwargs):
        raise error_type("snapshot rejected")

    monkeypatch.setattr(handler_module, "save_if_absent", fail_save)

    context = make_context(test_settings, setup_handler.session)

    with pytest.raises(TerminalJobError) as exc_info:
        handler_module.RepoSnapshotSyncHandler().run(context)

    assert exc_info.value.code == expected_code
    assert setup_handler.session.rolled_back is True
    assert setup_handler.session.closed is True
