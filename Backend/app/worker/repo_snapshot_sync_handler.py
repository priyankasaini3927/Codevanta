"""M5 executable handler for ``repo_snapshot_sync``.

Orchestrates the existing M1-P4 components without duplicating authorization,
GitHub retrieval, or snapshot persistence logic:

- Phase 1: short read transaction for ownership, installation lifecycle,
  and detached-safe repository retrieval context capture.
- Phase 2: DB-free default-branch HEAD resolution and commit/tree/blob retrieval.
- Phase 3: short write transaction for validated atomic insert-if-absent
  snapshot persistence.

This module never writes jobs columns or logs source content or payload values.
Unexpected configuration and persistence failures are left to the worker
runtime's existing safe terminal handler_error handling.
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

_INVALID_CODE = "repo_snapshot_invalid"
_INVALID_MESSAGE = "The repository snapshot is invalid."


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


def _terminal_snapshot_invalid() -> TerminalJobError:
    return TerminalJobError(
        _INVALID_MESSAGE,
        code=_INVALID_CODE,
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
        # Keep construction side-effect free. The default factory is only a
        # class reference; no HTTP transport or database connection is created.
        self._api_client_factory = api_client_factory or GitHubApiClient
        self._limits = (
            limits if limits is not None else RepositorySnapshotPersistenceLimits()
        )

        # Retrieval remains bounded, but must not silently discard content
        # that persistence is configured to reject. Otherwise oversized
        # snapshots could be truncated and incorrectly persisted as successful.
        #
        # Keep the retrieval limits at least as large as the persistence
        # limits. The persistence validator is responsible for enforcing the
        # actual snapshot storage limits.
        default_filter = RepositoryFileFilterConfig()

        self._file_filter = (
            file_filter
            if file_filter is not None
            else RepositoryFileFilterConfig(
                max_files=max(
                    default_filter.max_files,
                    self._limits.max_files,
                ),
                max_file_bytes=max(
                    default_filter.max_file_bytes,
                    self._limits.max_file_bytes,
                ),
                max_total_source_bytes=max(
                    default_filter.max_total_source_bytes,
                    self._limits.max_total_source_bytes,
                ),
            )
        )

    def run(self, context: JobExecutionContext) -> JobExecutionResult:
        """Execute one claimed ``repo_snapshot_sync`` job."""

        if not isinstance(context, JobExecutionContext):
            raise TypeError("context must be a JobExecutionContext")

        # The runtime has already validated the payload against
        # RepoSnapshotSyncPayload. Do not re-validate or mutate it here.
        repository_id = context.job.payload["repository_id"]
        user_id = context.job.payload["user_id"]

        # Phase 1: short read-only transaction.
        # Ownership validation precedes installation lifecycle validation.
        # The capture helper closes its session before returning the detached
        # retrieval context.
        try:
            retrieval_context = capture_repository_retrieval_context(
                session_factory=context.session_factory,
                repository_id=repository_id,
                user_id=user_id,
            )
        except (TerminalJobError, RetryableJobError) as exc:
            return _failure_result(exc)
        except (OperationalError, InterfaceError, SQLAlchemyTimeoutError):
            return _failure_result(_retryable_store_unavailable())

        # Phase 2: entirely DB-free GitHub operations.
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
            # A missing resolved commit/tree means the reference disappeared
            # after resolution. This is terminal, not a provider outage.
            # This exception must be caught before its provider-error parent.
            return _failure_result(_terminal_ref_unavailable())

        except GitHubAppConfigurationError:
            # Configuration errors are not provider outages. Let the worker
            # runtime classify them through its safe handler_error handling.
            raise

        except GitHubAppProviderError:
            return _failure_result(_retryable_provider_unavailable())

        # Verify that retrieval returned exactly the repository and commit
        # selected by the validated context and default-branch resolver.
        if (
            snapshot.repository_id != retrieval_context.repository_id
            or snapshot.github_repo_id != retrieval_context.github_repo_id
            or snapshot.repository_full_name != retrieval_context.repository_full_name
            or snapshot.commit_sha != commit_sha
        ):
            return _failure_result(_terminal_snapshot_invalid())

        # Phase 3: validate before opening the write transaction, then persist
        # atomically in one short caller-owned transaction.
        try:
            validate_snapshot_for_persistence(
                snapshot,
                limits=self._limits,
            )

            with context.session_factory() as db, db.begin():
                inserted = save_if_absent(
                    db,
                    snapshot,
                    limits=self._limits,
                )

                if not inserted:
                    # Never overwrite or repair an existing immutable snapshot.
                    # Read it through the strict validator so corrupt stored
                    # JSON reaches the runtime's safe handler_error handling.
                    get(
                        db,
                        snapshot.repository_id,
                        snapshot.commit_sha,
                    )

        except RepositorySnapshotTooLargeError as exc:
            return _failure_result(exc)

        except (OperationalError, InterfaceError, SQLAlchemyTimeoutError):
            # The store translates MySQL packet-too-large errors into
            # RepositorySnapshotTooLargeError before this handler.
            return _failure_result(_retryable_store_unavailable())

        return JobExecutionResult(outcome=JobOutcome.SUCCEEDED)


__all__ = ["RepoSnapshotSyncHandler"]
