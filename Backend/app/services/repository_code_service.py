"""Commit-pinned repository tree and source retrieval.

This service is intentionally read-only. It reuses the existing installation
GitHub API client, validates repository ownership through the existing
installation service, and never writes to the application database. Retrieved
source is returned as structured Pydantic data; it is never executed or
logged in full.
"""

from __future__ import annotations

import base64
import binascii
import fnmatch
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from types import MappingProxyType
from typing import Any
from urllib.parse import quote

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import (
    GitHubAppProviderError,
    GitHubResourceNotFoundError,
    NotFoundError,
)
from app.core.logging import get_logger
from app.models.repository import Repository
from app.models.user import User
from app.schemas.repository_code import (
    RepositoryCodeSnapshot,
    RepositorySourceFile,
    SkippedRepositoryFile,
    validate_commit_sha,
    validate_repository_id,
)
from app.services.github_api_client import GitHubApiClient
from app.services.installation_service import InstallationService

logger = get_logger(__name__)

_SHA_PATTERN = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_REGULAR_BLOB_MODES = frozenset({"100644", "100755"})
_SYMLINK_MODE = "120000"
_SUBMODULE_MODE = "160000"
_UNKNOWN_LANGUAGE = "unknown"
# C0/C1 controls are excluded except tab, carriage return and line feed.
_SUSPICIOUS_CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")


@dataclass(frozen=True)
class RepositoryFileFilterConfig:
    """Maintainable policy for selecting source files."""

    included_extensions: frozenset[str] = frozenset({".py", ".pyi"})
    language_by_extension: Mapping[str, str] = MappingProxyType(
        {".py": "Python", ".pyi": "Python"}
    )
    excluded_directory_names: frozenset[str] = frozenset(
        {
            ".git",
            ".github",
            ".idea",
            ".mypy_cache",
            ".nox",
            ".pytest_cache",
            ".tox",
            ".venv",
            ".vscode",
            "__pycache__",
            "build",
            "dist",
            "generated",
            "htmlcov",
            "node_modules",
            "out",
            "site-packages",
            "target",
            "venv",
        }
    )
    excluded_directory_suffixes: tuple[str, ...] = (".egg-info",)
    generated_file_suffixes: tuple[str, ...] = (
        "_pb2.py",
        "_pb2_grpc.py",
        "_pb2.pyi",
        "_pb2_grpc.pyi",
    )
    generated_file_patterns: tuple[str, ...] = (
        "*_pb2.py",
        "*_pb2_grpc.py",
        "*_pb2.pyi",
        "*_pb2_grpc.pyi",
        "*_generated.py",
        "generated_*.py",
    )
    max_file_bytes: int = 512 * 1024
    max_total_source_bytes: int = 64 * 1024 * 1024
    max_files: int = 500
    max_tree_entries: int = 100_000
    max_path_length: int = 4096

    def __post_init__(self) -> None:
        self._validate_positive_limits()
        included = self._normalize_extensions()
        languages = self._normalize_languages()
        for extension in included:
            if extension not in languages:
                raise ValueError(
                    "Every included extension must have a configured language."
                )
        object.__setattr__(self, "included_extensions", included)
        object.__setattr__(self, "language_by_extension", MappingProxyType(languages))
        object.__setattr__(
            self,
            "excluded_directory_names",
            frozenset(name.lower() for name in self.excluded_directory_names),
        )
        object.__setattr__(
            self,
            "excluded_directory_suffixes",
            tuple(suffix.lower() for suffix in self.excluded_directory_suffixes),
        )
        object.__setattr__(
            self,
            "generated_file_suffixes",
            tuple(suffix.lower() for suffix in self.generated_file_suffixes),
        )
        object.__setattr__(
            self,
            "generated_file_patterns",
            tuple(pattern.lower() for pattern in self.generated_file_patterns),
        )

    def _validate_positive_limits(self) -> None:
        for name in (
            "max_file_bytes",
            "max_total_source_bytes",
            "max_files",
            "max_tree_entries",
            "max_path_length",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError("Retrieval limits must be positive integers.")

    def _normalize_extensions(self) -> frozenset[str]:
        if not isinstance(self.included_extensions, (frozenset, set)):
            raise TypeError("included_extensions must be a set of extensions.")
        included = frozenset(
            extension.lower()
            for extension in self.included_extensions
            if isinstance(extension, str)
        )
        if (
            len(included) != len(self.included_extensions)
            or not included
            or any(not extension.startswith(".") for extension in included)
        ):
            raise ValueError("included_extensions must contain valid extensions.")
        return included

    def _normalize_languages(self) -> dict[str, str]:
        if not isinstance(self.language_by_extension, Mapping):
            raise TypeError("language_by_extension must be a mapping.")
        languages: dict[str, str] = {}
        for extension, language in self.language_by_extension.items():
            if (
                not isinstance(extension, str)
                or not extension.startswith(".")
                or not isinstance(language, str)
                or not language.strip()
            ):
                raise ValueError("language_by_extension contains an invalid entry.")
            languages[extension.lower()] = language.strip()
        return languages

    def language_for(self, extension: str) -> str:
        return self.language_by_extension.get(extension, _UNKNOWN_LANGUAGE)


@dataclass(frozen=True, slots=True)
class RepositoryRetrievalContext:
    """Detached-safe primitive metadata captured in the Phase 1 read view.

    No ORM instances or authorization/lifecycle fields are retained. Branch
    validation and HEAD resolution are deferred to P2; ``default_branch`` is
    carried through unchanged (including ``None``).
    """

    installation_api_id: int
    repository_id: str
    github_repo_id: int
    repository_name: str
    repository_full_name: str
    default_branch: str | None

    def __post_init__(self) -> None:
        if (
            isinstance(self.installation_api_id, bool)
            or not isinstance(self.installation_api_id, int)
            or self.installation_api_id <= 0
        ):
            raise ValueError("installation_api_id must be a positive integer")
        try:
            canonical_id = validate_repository_id(self.repository_id)
        except ValueError:
            raise ValueError(
                "repository_id must be a canonical lowercase UUID"
            ) from None
        if canonical_id != self.repository_id:
            raise ValueError("repository_id must be a canonical lowercase UUID")
        if (
            isinstance(self.github_repo_id, bool)
            or not isinstance(self.github_repo_id, int)
            or self.github_repo_id <= 0
        ):
            raise ValueError("github_repo_id must be a positive integer")
        if not isinstance(self.repository_name, str) or not self.repository_name:
            raise ValueError("repository_name must be a non-empty string")
        if (
            not isinstance(self.repository_full_name, str)
            or not self.repository_full_name
        ):
            raise ValueError("repository_full_name must be a non-empty string")
        # default_branch is intentionally not validated here (P2 owns refname
        # validation and terminal classification, including None/non-str).


class RepositoryCodeService:
    """Retrieve Python source files from a repository at one exact commit."""

    def __init__(
        self,
        db: Session,
        settings: Settings,
        api_client: GitHubApiClient | None = None,
        installation_service: InstallationService | None = None,
        file_filter: RepositoryFileFilterConfig | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.api_client = api_client or GitHubApiClient(settings)
        self.installation_service = installation_service or InstallationService(
            db, settings
        )
        self.file_filter = file_filter or RepositoryFileFilterConfig()

    def retrieve_repository_code(
        self,
        user: User,
        installation_id: int,
        repository_id: str,
        commit_sha: str,
    ) -> RepositoryCodeSnapshot:
        """Return structured source data for one owned repository commit."""
        if (
            isinstance(installation_id, bool)
            or not isinstance(installation_id, int)
            or installation_id <= 0
        ):
            raise ValueError("Installation ID must be a positive integer.")
        try:
            canonical_repository_id = validate_repository_id(repository_id)
        except ValueError:
            raise ValueError(
                "Repository ID must be a canonical lowercase UUID."
            ) from None

        installation = self.installation_service.get_installation_for_user(
            user, installation_id
        )
        # The installation lifecycle treats suspension as preventing repository
        # operations. Preserve ownership privacy by using the same safe error.
        if installation.suspended_at is not None:
            raise NotFoundError()
        repository = self.db.scalar(
            select(Repository).where(
                Repository.id == canonical_repository_id,
                Repository.installation_id == installation.id,
                Repository.is_active.is_(True),
            )
        )
        if repository is None:
            raise NotFoundError()

        requested_sha = self._validate_sha(commit_sha)
        owner, repo_name = self._owner_and_repo(repository.full_name)

        return self._retrieve_commit_scoped(
            api_client=self.api_client,
            file_filter=self.file_filter,
            installation_api_id=installation.installation_id,
            owner=owner,
            repo_name=repo_name,
            repository_id=repository.id,
            github_repo_id=repository.github_repo_id,
            repository_name=repository.name,
            repository_full_name=repository.full_name,
            requested_sha=requested_sha,
        )

    @classmethod
    def retrieve_repository_code_for_context(
        cls,
        context: RepositoryRetrievalContext,
        commit_sha: str,
        *,
        api_client: GitHubApiClient,
        file_filter: RepositoryFileFilterConfig | None = None,
    ) -> RepositoryCodeSnapshot:
        """DB-free commit-pinned retrieval for a detached-safe context.

        Opens no database session, executes no database queries, and performs
        no ORM attribute access. P2 HEAD resolution is not performed here; the
        caller supplies the canonical ``commit_sha``.
        """
        if not isinstance(context, RepositoryRetrievalContext):
            raise TypeError("context must be a RepositoryRetrievalContext")
        get_json = getattr(api_client, "get_json", None)
        if not callable(get_json):
            raise TypeError("api_client must expose a callable get_json")

        requested_sha = cls._validate_sha(commit_sha)
        owner, repo_name = cls._owner_and_repo(context.repository_full_name)

        return cls._retrieve_commit_scoped(
            api_client=api_client,
            file_filter=file_filter or RepositoryFileFilterConfig(),
            installation_api_id=context.installation_api_id,
            owner=owner,
            repo_name=repo_name,
            repository_id=context.repository_id,
            github_repo_id=context.github_repo_id,
            repository_name=context.repository_name,
            repository_full_name=context.repository_full_name,
            requested_sha=requested_sha,
        )

    @staticmethod
    def _retrieve_commit_scoped(
        *,
        api_client: GitHubApiClient,
        file_filter: RepositoryFileFilterConfig,
        installation_api_id: int,
        owner: str,
        repo_name: str,
        repository_id: str,
        github_repo_id: int,
        repository_name: str,
        repository_full_name: str,
        requested_sha: str,
    ) -> RepositoryCodeSnapshot:
        """Shared DB-free GitHub retrieval core for both public entry points."""
        commit_path = RepositoryCodeService._repository_path(
            owner, repo_name, f"commits/{requested_sha}"
        )
        commit_payload = api_client.get_json(installation_api_id, commit_path)
        resolved_sha, tree_sha = RepositoryCodeService._parse_commit(
            commit_payload, requested_sha
        )

        tree_path = RepositoryCodeService._repository_path(
            owner, repo_name, f"git/trees/{tree_sha}"
        )
        tree_payload = api_client.get_json(
            installation_api_id,
            tree_path,
            params={"recursive": "1"},
        )
        entries = RepositoryCodeService._parse_tree(tree_payload)
        if len(entries) > file_filter.max_tree_entries:
            raise GitHubAppProviderError(
                "Repository tree is too large to retrieve safely."
            )

        selected: list[tuple[str, str, int]] = []
        skipped: list[SkippedRepositoryFile] = []
        for entry in entries:
            if not isinstance(entry, dict):
                skipped.append(
                    SkippedRepositoryFile(
                        file_path="<invalid>", reason="invalid_tree_entry"
                    )
                )
                continue
            path = entry.get("path")
            if not isinstance(path, str) or not path:
                skipped.append(
                    SkippedRepositoryFile(
                        file_path="<invalid>", reason="invalid_tree_entry"
                    )
                )
                continue
            reason = RepositoryCodeService._filter_reason_for(file_filter, path, entry)
            if reason is not None:
                skipped.append(SkippedRepositoryFile(file_path=path, reason=reason))
                continue
            sha = RepositoryCodeService._validate_sha(
                entry.get("sha"), allow_error=True
            )
            size = entry.get("size")
            if (
                sha is None
                or isinstance(size, bool)
                or not isinstance(size, int)
                or size < 0
            ):
                skipped.append(
                    SkippedRepositoryFile(file_path=path, reason="invalid_tree_entry")
                )
                continue
            # Enforce byte budgets before any blob request.
            if size > file_filter.max_file_bytes:
                skipped.append(
                    SkippedRepositoryFile(file_path=path, reason="oversized_file")
                )
                continue
            if size > file_filter.max_total_source_bytes:
                skipped.append(
                    SkippedRepositoryFile(
                        file_path=path, reason="total_size_limit_exceeded"
                    )
                )
                continue
            selected.append((path, sha, size))

        files: list[RepositorySourceFile] = []
        attempted_fetches = 0
        total_source_bytes = 0
        for path, blob_sha, size in selected:
            if attempted_fetches >= file_filter.max_files:
                skipped.append(
                    SkippedRepositoryFile(file_path=path, reason="file_limit_exceeded")
                )
                continue
            if total_source_bytes + size > file_filter.max_total_source_bytes:
                skipped.append(
                    SkippedRepositoryFile(
                        file_path=path, reason="total_size_limit_exceeded"
                    )
                )
                continue
            attempted_fetches += 1
            content, failure_reason = RepositoryCodeService._fetch_source_for(
                api_client,
                file_filter,
                installation_api_id,
                owner,
                repo_name,
                path,
                blob_sha,
                size,
            )
            if failure_reason is not None:
                skipped.append(
                    SkippedRepositoryFile(file_path=path, reason=failure_reason)
                )
                continue
            assert content is not None
            files.append(
                RepositoryCodeService._make_source_file(
                    file_filter=file_filter,
                    repository_id=repository_id,
                    github_repo_id=github_repo_id,
                    repository_name=repository_name,
                    commit_sha=resolved_sha,
                    path=path,
                    size=size,
                    content=content,
                )
            )
            total_source_bytes += size

        return RepositoryCodeSnapshot(
            repository_id=repository_id,
            github_repo_id=github_repo_id,
            repository_name=repository_name,
            repository_full_name=repository_full_name,
            commit_sha=resolved_sha,
            files=files,
            skipped_files=skipped,
            total_tree_entries=len(entries),
            selected_file_count=len(selected),
            retrieved_file_count=len(files),
        )

    @staticmethod
    def _validate_sha(value: object, *, allow_error: bool = False) -> str | None:
        try:
            return validate_commit_sha(value)
        except ValueError:
            if allow_error:
                return None
            raise

    @staticmethod
    def _owner_and_repo(full_name: object) -> tuple[str, str]:
        if not isinstance(full_name, str):
            raise GitHubAppProviderError()
        parts = full_name.split("/")
        if len(parts) != 2:
            raise GitHubAppProviderError()
        for part in parts:
            if (
                not part
                or part in {".", ".."}
                or any(character.isspace() for character in part)
                or any(character in part for character in "\r\n\\?#")
            ):
                raise GitHubAppProviderError()
        return parts[0], parts[1]

    @staticmethod
    def _repository_path(owner: str, repo_name: str, suffix: str) -> str:
        return f"/repos/{quote(owner, safe='')}/{quote(repo_name, safe='')}/{suffix}"

    @staticmethod
    def _parse_commit(payload: Any, requested_sha: str) -> tuple[str, str]:
        if not isinstance(payload, dict):
            raise GitHubAppProviderError()
        returned_sha = RepositoryCodeService._validate_sha(
            payload.get("sha"), allow_error=True
        )
        if returned_sha != requested_sha:
            raise GitHubAppProviderError()
        commit = payload.get("commit")
        if not isinstance(commit, dict):
            raise GitHubAppProviderError()
        tree = commit.get("tree")
        if not isinstance(tree, dict):
            raise GitHubAppProviderError()
        tree_sha = RepositoryCodeService._validate_sha(
            tree.get("sha"), allow_error=True
        )
        if tree_sha is None:
            raise GitHubAppProviderError()
        return returned_sha, tree_sha

    @staticmethod
    def _parse_tree(payload: Any) -> list[Any]:
        if not isinstance(payload, dict):
            raise GitHubAppProviderError()
        entries = payload.get("tree")
        if not isinstance(entries, list):
            raise GitHubAppProviderError()
        truncated = payload.get("truncated")
        if not isinstance(truncated, bool):
            raise GitHubAppProviderError()
        if truncated:
            raise GitHubAppProviderError(
                "Repository tree is too large to retrieve safely."
            )
        return entries

    def _filter_reason(self, path: str, entry: dict[str, Any]) -> str | None:
        return self._filter_reason_for(self.file_filter, path, entry)

    @staticmethod
    def _filter_reason_for(
        file_filter: RepositoryFileFilterConfig,
        path: str,
        entry: dict[str, Any],
    ) -> str | None:
        if len(path) > file_filter.max_path_length:
            return "invalid_tree_entry"
        if any(character in path for character in "\x00\r\n") or "\\" in path:
            return "invalid_tree_entry"
        parts = path.split("/")
        if not parts or any(part in {"", ".", ".."} for part in parts):
            return "invalid_tree_entry"

        mode = entry.get("mode")
        if entry.get("type") == "commit" or mode == _SUBMODULE_MODE:
            return "submodule"
        if mode == _SYMLINK_MODE:
            return "symlink"
        if entry.get("type") != "blob":
            return "not_a_source_file"
        if mode not in _REGULAR_BLOB_MODES:
            return "invalid_tree_entry"

        directories = parts[:-1]
        for directory in directories:
            lowered = directory.lower()
            if lowered in file_filter.excluded_directory_names:
                return "excluded_directory"
            if any(
                lowered.endswith(suffix)
                for suffix in file_filter.excluded_directory_suffixes
            ):
                return "excluded_directory"

        file_name = parts[-1]
        lowered_file_name = file_name.lower()
        extension = PurePosixPath(file_name).suffix.lower()
        if extension not in file_filter.included_extensions:
            return "unsupported_file"
        if any(
            lowered_file_name.endswith(suffix)
            for suffix in file_filter.generated_file_suffixes
        ):
            return "generated_file"
        if any(
            fnmatch.fnmatchcase(lowered_file_name, pattern)
            for pattern in file_filter.generated_file_patterns
        ):
            return "generated_file"
        return None

    def _fetch_source(
        self,
        installation_id: int,
        owner: str,
        repo_name: str,
        path: str,
        blob_sha: str,
        expected_size: int,
    ) -> tuple[str | None, str | None]:
        return self._fetch_source_for(
            self.api_client,
            self.file_filter,
            installation_id,
            owner,
            repo_name,
            path,
            blob_sha,
            expected_size,
        )

    @staticmethod
    def _fetch_source_for(
        api_client: GitHubApiClient,
        file_filter: RepositoryFileFilterConfig,
        installation_id: int,
        owner: str,
        repo_name: str,
        path: str,
        blob_sha: str,
        expected_size: int,
    ) -> tuple[str | None, str | None]:
        del path  # Kept in the call signature for readability; never logged.
        blob_path = RepositoryCodeService._repository_path(
            owner, repo_name, f"git/blobs/{blob_sha}"
        )
        try:
            # A missing blob is a per-file condition. Authentication, rate-limit,
            # transport and server failures remain generic provider errors.
            payload = api_client.get_json(
                installation_id,
                blob_path,
                allow_missing=True,
            )
        except GitHubResourceNotFoundError:
            logger.warning("GitHub blob was unavailable")
            return None, "file_unavailable"

        if not isinstance(payload, dict) or payload.get("encoding") != "base64":
            return None, "unsupported_encoding"
        returned_sha = RepositoryCodeService._validate_sha(
            payload.get("sha"), allow_error=True
        )
        if returned_sha != blob_sha:
            return None, "blob_sha_mismatch"
        encoded = payload.get("content")
        if not isinstance(encoded, str):
            return None, "unsupported_encoding"

        expected_encoded_length = 4 * ((expected_size + 2) // 3)
        # Bound work before joining potentially hostile whitespace-heavy input.
        if len(encoded) > expected_encoded_length + 4096:
            return None, "size_mismatch"
        compact = "".join(encoded.split())
        if len(compact) != expected_encoded_length:
            return None, "size_mismatch"
        try:
            decoded = base64.b64decode(compact, validate=True)
        except (binascii.Error, ValueError):
            return None, "invalid_content_encoding"

        reported_size = payload.get("size")
        if (
            isinstance(reported_size, bool)
            or not isinstance(reported_size, int)
            or reported_size != len(decoded)
            or expected_size != len(decoded)
        ):
            return None, "size_mismatch"
        if len(decoded) > file_filter.max_file_bytes:
            return None, "oversized_file"

        try:
            text = decoded.decode("utf-8")
        except UnicodeDecodeError:
            return None, "non_utf8_content"
        if _SUSPICIOUS_CONTROL_CHARACTERS.search(text):
            return None, "binary_content"
        return text, None

    def _source_file(
        self,
        *,
        repository: Repository,
        commit_sha: str,
        path: str,
        size: int,
        content: str,
    ) -> RepositorySourceFile:
        return self._make_source_file(
            file_filter=self.file_filter,
            repository_id=repository.id,
            github_repo_id=repository.github_repo_id,
            repository_name=repository.name,
            commit_sha=commit_sha,
            path=path,
            size=size,
            content=content,
        )

    @staticmethod
    def _make_source_file(
        *,
        file_filter: RepositoryFileFilterConfig,
        repository_id: str,
        github_repo_id: int,
        repository_name: str,
        commit_sha: str,
        path: str,
        size: int,
        content: str,
    ) -> RepositorySourceFile:
        parts = path.split("/")
        file_name = parts[-1]
        extension = PurePosixPath(file_name).suffix.lower()
        return RepositorySourceFile(
            repository_id=repository_id,
            github_repo_id=github_repo_id,
            repository_name=repository_name,
            commit_sha=commit_sha,
            file_path=path,
            file_name=file_name,
            file_extension=extension,
            detected_language=file_filter.language_for(extension),
            file_size=size,
            source_content=content,
            directory_hierarchy=parts[:-1],
        )
