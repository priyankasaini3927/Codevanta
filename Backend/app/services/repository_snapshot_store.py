"""Narrow persistence store for commit-pinned repository snapshots.

P4 owns only schema serialization, size gates, and atomic insert-if-absent /
strict-read operations. It does not orchestrate a handler, call GitHub, or
write any ``jobs`` columns.

Error contract (see architecture contract -º8.5 and -º9):

- Size violations and MySQL ``ER_NET_PACKET_TOO_LARGE`` (1153) raise
  ``RepositorySnapshotTooLargeError`` (existing safe TERMINAL
  ``repo_snapshot_too_large``).
- Recoverable DB availability errors (``OperationalError`` other than 1153,
  ``InterfaceError``, ``SQLAlchemyTimeoutError``) propagate unchanged so the
  caller can classify them as RETRYABLE ``repo_snapshot_store_unavailable``.
- Non-duplicate ``IntegrityError`` and corrupt stored JSON propagate unchanged
  to the runtime's unexpected-exception branch (existing safe TERMINAL
  ``handler_error``); no row is silently repaired, overwritten, or deleted.
"""

from __future__ import annotations

import json
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.python_source_parser import count_source_lines
from app.core.repository_snapshot_limits import RepositorySnapshotPersistenceLimits
from app.models.repository_snapshot import RepositorySnapshot
from app.schemas.repository_code import (
    RepositoryCodeSnapshot,
    validate_commit_sha,
    validate_repository_id,
)
from app.worker.errors import TerminalJobError

_MYSQL_PACKET_TOO_LARGE_ERRNO = 1153


class RepositorySnapshotTooLargeError(TerminalJobError):
    """Safe terminal outcome reusing the approved ``repo_snapshot_too_large`` code."""

    code = "repo_snapshot_too_large"
    message = "Repository snapshot exceeds persistence limits."


def serialize_snapshot(snapshot: RepositoryCodeSnapshot) -> dict:
    """Return the native JSON dictionary to persist in ``snapshot_json``."""

    if not isinstance(snapshot, RepositoryCodeSnapshot):
        raise TypeError("snapshot must be a RepositoryCodeSnapshot")
    return snapshot.model_dump(mode="json")


def canonical_snapshot_json_bytes(data: dict) -> bytes:
    """Measure canonical UTF-8 JSON bytes of the full snapshot dictionary."""

    try:
        encoded = json.dumps(
            data,
            allow_nan=False,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError):
        raise ValueError("Snapshot JSON is not canonical-JSON serializable.") from None
    return encoded.encode("utf-8")


def validate_snapshot_for_persistence(
    snapshot: RepositoryCodeSnapshot,
    limits: RepositorySnapshotPersistenceLimits | None = None,
) -> dict:
    """Enforce all persistence limits and return the native JSON dictionary."""

    if not isinstance(snapshot, RepositoryCodeSnapshot):
        raise TypeError("snapshot must be a RepositoryCodeSnapshot")
    if not isinstance(limits, RepositorySnapshotPersistenceLimits | None):
        raise TypeError("limits must be RepositorySnapshotPersistenceLimits or None")
    bounds = limits or RepositorySnapshotPersistenceLimits()

    validate_repository_id(snapshot.repository_id)
    validate_commit_sha(snapshot.commit_sha)

    if len(snapshot.files) > bounds.max_files:
        raise RepositorySnapshotTooLargeError
    # Reject the 1,001st skip; no aggregate sentinel and no change to
    # selected_file_count or Day 6 accounting.
    if len(snapshot.skipped_files) > bounds.max_skipped_files:
        raise RepositorySnapshotTooLargeError

    total_source_bytes = 0
    for source_file in snapshot.files:
        encoded_content = source_file.source_content.encode("utf-8")
        if (
            source_file.file_size > bounds.max_file_bytes
            or len(encoded_content) > bounds.max_file_bytes
            or count_source_lines(source_file.source_content) > bounds.max_source_lines
        ):
            raise RepositorySnapshotTooLargeError
        total_source_bytes += len(encoded_content)
        if total_source_bytes > bounds.max_total_source_bytes:
            raise RepositorySnapshotTooLargeError

    data = serialize_snapshot(snapshot)
    if len(canonical_snapshot_json_bytes(data)) > bounds.max_serialized_snapshot_bytes:
        raise RepositorySnapshotTooLargeError
    return data


def _has_packet_too_large_errno(exc: BaseException | None, *, depth: int = 0) -> bool:
    if exc is None or depth > 3:
        return False
    for candidate in (exc, getattr(exc, "orig", None)):
        errno = getattr(candidate, "errno", None)
        args = getattr(candidate, "args", ())
        if errno == _MYSQL_PACKET_TOO_LARGE_ERRNO or (
            args and args[0] == _MYSQL_PACKET_TOO_LARGE_ERRNO
        ):
            return True
    return _has_packet_too_large_errno(
        exc.__cause__, depth=depth + 1
    ) or _has_packet_too_large_errno(exc.__context__, depth=depth + 1)


def _insert_if_absent_statement(
    bind_dialect_name: str,
    repository_id: str,
    commit_sha: str,
    data: dict,
    *,
    row_id: str | None = None,
):
    table = RepositorySnapshot.__table__
    values = {
        "id": row_id or str(uuid4()),
        "repository_id": repository_id,
        "commit_sha": commit_sha,
        # Native JSON dict, never a pre-encoded JSON string.
        "snapshot_json": data,
    }
    if bind_dialect_name in {"mysql", "mariadb"}:
        # No-op self-assignment on duplicate key: never overwrites an existing
        # snapshot_json or created_at.
        return (
            mysql_insert(table)
            .values(**values)
            .on_duplicate_key_update(repository_id=table.c.repository_id)
        )
    return (
        sqlite_insert(table)
        .values(**values)
        .on_conflict_do_nothing(index_elements=["repository_id", "commit_sha"])
    )


def save_if_absent(
    db: Session,
    snapshot: RepositoryCodeSnapshot,
    *,
    limits: RepositorySnapshotPersistenceLimits | None = None,
) -> bool:
    """Atomically insert a snapshot if absent; return True only if inserted.

    The caller owns the short transaction (Phase 3 ``with db.begin():``).
    No preliminary SELECT, no overwrite, and no ``Job`` row locking.
    """

    data = validate_snapshot_for_persistence(snapshot, limits=limits)
    repository_id = validate_repository_id(snapshot.repository_id)
    commit_sha = validate_commit_sha(snapshot.commit_sha)
    dialect_name = db.get_bind().dialect.name
    row_id = str(uuid4())
    statement = _insert_if_absent_statement(
        dialect_name,
        repository_id,
        commit_sha,
        data,
        row_id=row_id,
    )
    try:
        result = db.connection().execute(statement)
    except OperationalError as exc:
        if _has_packet_too_large_errno(exc):
            raise RepositorySnapshotTooLargeError from None
        raise
    rowcount = result.rowcount
    if rowcount not in (0, 1):
        raise RuntimeError("Unexpected snapshot insert-if-absent row count.")
    if dialect_name in {"mysql", "mariadb"} and rowcount == 1:
        # SQLAlchemy enables CLIENT.FOUND_ROWS on PyMySQL, so a no-op
        # ON DUPLICATE KEY UPDATE also reports rowcount == 1. Compare the
        # winning surrogate id with the id used by this INSERT: an existing
        # snapshot keeps its original id and is never modified. This read
        # happens after the atomic insert, never before it.
        # FOR UPDATE is a current/locking read in InnoDB: unlike an ordinary
        # consistent SELECT under REPEATABLE READ, it sees the winner's
        # committed row even if this transaction established its snapshot
        # before the competing insert.
        table = RepositorySnapshot.__table__
        winning_id = (
            db.connection()
            .execute(
                select(table.c.id)
                .where(
                    table.c.repository_id == repository_id,
                    table.c.commit_sha == commit_sha,
                )
                .with_for_update()
            )
            .scalar_one()
        )
        return winning_id == row_id
    return rowcount == 1


def get(
    db: Session, repository_id: str, commit_sha: str
) -> RepositoryCodeSnapshot | None:
    """Return a strictly validated snapshot for the identity pair, or ``None``."""

    canonical_repository_id = validate_repository_id(repository_id)
    canonical_commit_sha = validate_commit_sha(commit_sha)
    table = RepositorySnapshot.__table__
    raw = db.scalar(
        select(table.c.snapshot_json).where(
            table.c.repository_id == canonical_repository_id,
            table.c.commit_sha == canonical_commit_sha,
        )
    )
    if raw is None:
        return None
    return RepositoryCodeSnapshot.model_validate(raw)


__all__ = [
    "RepositorySnapshotTooLargeError",
    "canonical_snapshot_json_bytes",
    "get",
    "save_if_absent",
    "serialize_snapshot",
    "validate_snapshot_for_persistence",
]
