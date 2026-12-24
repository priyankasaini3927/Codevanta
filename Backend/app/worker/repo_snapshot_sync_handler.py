"""M5 executable handler for ``repo_snapshot_sync``.

Orchestrates the existing M1–P4 components without duplicating authorization,
GitHub retrieval, or snapshot persistence logic:

- Phase 1 (short read transaction): M3 ownership/eligibility, M4 installation
  lifecycle, and P3 detached-safe ``RepositoryRetrievalContext`` capture.
- Phase 2 (no DB session or transaction): P2 default-branch HEAD resolution and
  P3 DB-free commit/tree/blob retrieval.
- Phase 3 (short write transaction): P4 size/serialization validation and
  atomic insert-if-absent persistence.

This module never writes ``jobs`` columns, never logs source content or payload
values, and lets configuration errors and unexpected persistence failures reach
the worker runtime's existing safe terminal ``handler_error`` handling.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError

from app.core.exceptions import (
    GitHubAppConfigurationError,
    GitHubAppProviderError,
    GitHubResourceNotFoundError,
)
from app.core.repository_snapshot_limits import RepositorySnapshotPersistenceLimits
from app.services.github_api_client import GitHubApiClient
from app.services.repository_code_service import (
    RepositoryCodeService,
    RepositoryFileFilterConfig,
)
from app.services.repository_snapshot_store import (
    RepositorySnapshotTooLargeError,
    get,
    save_if_absent,
    validate_snapshot_for_persistence,
)
from app.worker.contracts import (
    JobExecutionContext,
    JobExecutionResult,
    JobFailureClass,
    JobOutcome,
)
from app.worker.errors import RetryableJobError, TerminalJobError
from app.worker.repo_snapshot_context import capture_repository_retrieval_context
from app.worker.repo_snapshot_ref_resolver import (
    REPO_SNAPSHOT_PROVIDER_UNAVAILABLE_CODE,
    REPO_SNAPSHOT_REF_UNAVAILABLE_CODE,
    REPO_SNAPSHOT_RESOLUTION_MESSAGE,
    resolve_repository_default_branch_head,
)

if TYPE_CHECKING:
    from app.core.config import Settings

_STORE_UNAVAILABLE_CODE = "repo_snapshot_store_unavailable"
_STORE_UNAVAILABLE_MESSAGE = "Repository snapshot synchronization failed."


def _failure_result(exc: TerminalJobError | RetryableJobError) -> JobExecutionResult:
    """Convert a safe typed worker error into a typed handler result."""

    failure_class = (
        JobFailureClass.RETRYABLE
        if isinstance(exc, RetryableJobError)
        else JobFailureClass.TERMINAL
    )
    return JobExecutionResult(
        outcome=JobOutcome.FAILED,
        failure_class=failure_class,
        error_code=exc.code,
        error_message=exc.message,
    )


def _terminal_ref_unavailable() -> TerminalJobError:
    return TerminalJobError(
        REPO_SNAPSHOT_RESOLUTION_MESSAGE,
        code=REPO_SNAPSHOT_REF_UNAVAILABLE_CODE,
    )


def _retryable_provider_unavailable() -> RetryableJobError:
    return RetryableJobError(
        REPO_SNAPSHOT_RESOLUTION_MESSAGE,
        code=REPO_SNAPSHOT_PROVIDER_UNAVAILABLE_CODE,
    )


def _retryable_store_unavailable() -> RetryableJobError:
    return RetryableJobError(
        _STORE_UNAVAILABLE_MESSAGE,
        code=_STORE_UNAVAILABLE_CODE,
    )


class RepoSnapshotSyncHandler:
    """Commit-pinned snapshot synchronization for one executable job."""

    job_type: str = "repo_snapshot_sync"

    def __init__(
        self,
        *,
        api_client_factory: Callable[[Settings], GitHubApiClient] | None = None,
        limits: RepositorySnapshotPersistenceLimits | None = None,
        file_filter: RepositoryFileFilterConfig | None = None,
    ) -> None:
        # The default factory is a class reference only: no GitHub client, HTTP
        # transport, or database connection is constructed at import/init time.
        self._api_client_factory = api_client_factory or GitHubApiClient
        self._limits = limits or RepositorySnapshotPersistenceLimits()
        self._file_filter = file_filter

    def run(self, context: JobExecutionContext) -> JobExecutionResult:
        """Execute one claimed ``repo_snapshot_sync`` job."""

        # Payload was already validated by ClaimedJob against
        # RepoSnapshotSyncPayload; do not re-validate or mutate it.
        repository_id = context.job.payload["repository_id"]
        user_id = context.job.payload["user_id"]

        # Phase 1 — one short read-only transaction: M3, then M4, then capture.
        # capture_repository_retrieval_context rolls back and closes its session
        # in a finally block, so no read view survives into Phase 2.
        try:
            retrieval_context = capture_repository_retrieval_context(
                session_factory=context.session_factory,
                repository_id=repository_id,
                user_id=user_id,
            )
        except (TerminalJobError, RetryableJobError) as exc:
            return _failure_result(exc)

        # Phase 2 — entirely DB-free: HEAD resolution + commit/tree/blob GETs.
        try:
            api_client = self._api_client_factory(context.settings)
            commit_sha = resolve_repository_default_branch_head(
                api_client=api_client,
                installation_api_id=retrieval_context.installation_api_id,
                repository_full_name=retrieval_context.repository_full_name,
                default_branch=retrieval_context.default_branch,
            )
            snapshot = RepositoryCodeService.retrieve_repository_code_for_context(
                retrieval_context,
                commit_sha,
                api_client=api_client,
                file_filter=self._file_filter,
            )
        except (TerminalJobError, RetryableJobError) as exc:
            return _failure_result(exc)
        except GitHubResourceNotFoundError:
            # A 404/410 on the resolved commit or tree means the ref disappeared
            # after P2 resolution, not a provider outage. Must precede the
            # GitHubAppProviderError handler because it is a subclass.
            return _failure_result(_terminal_ref_unavailable())
        except GitHubAppConfigurationError:
            # Not a provider outage; propagate for the runtime's existing safe
            # terminal `handler_error` outcome.
            raise
        except GitHubAppProviderError:
            return _failure_result(_retryable_provider_unavailable())

        # Phase 3 — enforce all P4 size/serialization gates before any write
        # transaction, then persist atomically in one caller-owned short unit.
        try:
            validate_snapshot_for_persistence(snapshot, limits=self._limits)
            with context.session_factory() as db, db.begin():
                if not save_if_absent(db, snapshot, limits=self._limits):
                    # The existing row is never overwritten or repaired. P4's
                    # get() strictly validates the stored JSON; a ValidationError
                    # propagates unwrapped to the runtime's safe terminal
                    # `handler_error` handling.
                    get(db, snapshot.repository_id, snapshot.commit_sha)
        except RepositorySnapshotTooLargeError as exc:
            return _failure_result(exc)
        except (OperationalError, InterfaceError, SQLAlchemyTimeoutError):
            # save_if_absent already translates MySQL error 1153 into
            # RepositorySnapshotTooLargeError above.
            return _failure_result(_retryable_store_unavailable())

        return JobExecutionResult(outcome=JobOutcome.SUCCEEDED)


__all__ = ["RepoSnapshotSyncHandler"]
