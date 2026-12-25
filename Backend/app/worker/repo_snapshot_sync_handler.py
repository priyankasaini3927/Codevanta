"""Executable worker handler for immutable repository snapshot synchronization.

Phases:
1. Validate ownership and installation lifecycle; capture detached context.
2. Resolve default-branch HEAD and retrieve source without a DB session.
3. Persist the immutable snapshot in a fresh, short write transaction.

The worker runtime remains responsible for job lifecycle state and lease fencing.
"""

from __future__ import annotations

from sqlalchemy.exc import (
    InterfaceError,
    OperationalError,
    SQLAlchemyError,
)
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError

from app.core.exceptions import GitHubAppProviderError
from app.services.github_api_client import GitHubApiClient
from app.services.repository_code_service import (
    RepositoryCodeService,
    RepositoryFileFilterConfig,
)
from app.services.repository_snapshot_store import (
    RepositorySnapshotInvalidError,
    RepositorySnapshotTooLargeError,
    save_if_absent,
)
from app.worker.contracts import (
    JobExecutionContext,
    JobExecutionResult,
    JobOutcome,
)
from app.worker.errors import RetryableJobError, TerminalJobError
from app.worker.repo_snapshot_context import (
    capture_repository_retrieval_context,
)
from app.worker.repo_snapshot_ref_resolver import (
    resolve_repository_default_branch_head,
)

_JOB_TYPE = "repo_snapshot_sync"

_ACCESS_DENIED_CODE = "repo_snapshot_access_denied"
_OWNER_UNAVAILABLE_CODE = "repo_snapshot_owner_unavailable"
_REF_UNAVAILABLE_CODE = "repo_snapshot_ref_unavailable"
_PROVIDER_UNAVAILABLE_CODE = "repo_snapshot_provider_unavailable"
_STORE_UNAVAILABLE_CODE = "repo_snapshot_store_unavailable"
_TOO_LARGE_CODE = "repo_snapshot_too_large"
_INVALID_CODE = "repo_snapshot_invalid"

_ACCESS_DENIED_MESSAGE = "Repository snapshot synchronization failed."
_OWNER_UNAVAILABLE_MESSAGE = "Repository ownership could not be validated."
_REF_UNAVAILABLE_MESSAGE = "The repository default-branch reference is unavailable."
_PROVIDER_UNAVAILABLE_MESSAGE = "The repository provider is temporarily unavailable."
_STORE_UNAVAILABLE_MESSAGE = "The repository snapshot could not be stored."
_TOO_LARGE_MESSAGE = "The repository snapshot exceeds configured safety limits."
_INVALID_MESSAGE = "The repository snapshot is invalid."


def _retrieval_filter() -> RepositoryFileFilterConfig:
    """Keep retrieval limits aligned with immutable snapshot persistence."""

    return RepositoryFileFilterConfig(
        max_files=250,
        max_file_bytes=512 * 1024,
        max_total_source_bytes=8 * 1024 * 1024,
        max_tree_entries=100_000,
        max_path_length=4096,
    )


class RepoSnapshotSyncHandler:
    """Synchronize and persist one repository's current default-branch snapshot."""

    job_type = _JOB_TYPE

    def run(self, context: JobExecutionContext) -> JobExecutionResult:
        if not isinstance(context, JobExecutionContext):
            raise TypeError("context must be a JobExecutionContext")

        payload = context.job.payload
        repository_id = payload["repository_id"]
        user_id = payload["user_id"]

        # Construct the provider client once. It resolves installation
        # credentials at execution time, never from the job payload.
        api_client = GitHubApiClient(context.settings)

        # Phase 1: short read-only DB session. M3 ownership validation runs
        # before M4 lifecycle validation. No ORM instances escape this phase.
        try:
            retrieval_context = capture_repository_retrieval_context(
                session_factory=context.session_factory,
                repository_id=repository_id,
                user_id=user_id,
            )
        except TerminalJobError:
            raise
        except (OperationalError, InterfaceError, SQLAlchemyTimeoutError):
            raise RetryableJobError(
                _STORE_UNAVAILABLE_MESSAGE,
                code=_STORE_UNAVAILABLE_CODE,
            ) from None
        except SQLAlchemyError:
            raise RetryableJobError(
                _STORE_UNAVAILABLE_MESSAGE,
                code=_STORE_UNAVAILABLE_CODE,
            ) from None

        # Phase 2: no database session is open during GitHub HTTP calls.
        try:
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
                file_filter=_retrieval_filter(),
            )
        except TerminalJobError:
            raise
        except GitHubAppProviderError:
            raise RetryableJobError(
                _PROVIDER_UNAVAILABLE_MESSAGE,
                code=_PROVIDER_UNAVAILABLE_CODE,
            ) from None

        # Verify that the retrieved object is exactly the repository and
        # commit selected by the validated context and P2 resolver.
        if (
            snapshot.repository_id != retrieval_context.repository_id
            or snapshot.github_repo_id != retrieval_context.github_repo_id
            or snapshot.repository_full_name != retrieval_context.repository_full_name
            or snapshot.commit_sha != commit_sha
        ):
            raise TerminalJobError(
                _INVALID_MESSAGE,
                code=_INVALID_CODE,
            )

        # Phase 3: persist in a new, short write transaction. No GitHub calls
        # occur while this session or transaction is open.
        session = context.session_factory()
        try:
            save_if_absent(session, snapshot)
            session.commit()
        except RepositorySnapshotTooLargeError:
            session.rollback()
            raise TerminalJobError(
                _TOO_LARGE_MESSAGE,
                code=_TOO_LARGE_CODE,
            ) from None
        except RepositorySnapshotInvalidError:
            session.rollback()
            raise TerminalJobError(
                _INVALID_MESSAGE,
                code=_INVALID_CODE,
            ) from None
        except SQLAlchemyError:
            session.rollback()
            raise RetryableJobError(
                _STORE_UNAVAILABLE_MESSAGE,
                code=_STORE_UNAVAILABLE_CODE,
            ) from None
        finally:
            session.close()

        return JobExecutionResult(outcome=JobOutcome.SUCCEEDED)


__all__ = ["RepoSnapshotSyncHandler"]
