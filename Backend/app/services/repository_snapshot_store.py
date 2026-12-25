from __future__ import annotations

import json
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.models.repository_snapshot import RepositorySnapshot
from app.schemas.repository_code import RepositoryCodeSnapshot

MAX_FILES = 250
MAX_FILE_BYTES = 512 * 1024
MAX_TOTAL_SOURCE_BYTES = 8 * 1024 * 1024
MAX_SERIALIZED_SNAPSHOT_BYTES = 16 * 1024 * 1024
MAX_FILE_LINES = 50_000
MAX_PATH_LENGTH = 4096
MAX_SKIPPED_FILES = 1000

AGGREGATED_SKIPPED_PATH = "<skipped_files_aggregated>"
AGGREGATED_SKIPPED_REASON = "skipped_file_limit_exceeded"


class RepositorySnapshotTooLargeError(Exception):
    pass


class RepositorySnapshotInvalidError(Exception):
    pass


def _serialized_bytes(data: dict) -> bytes:
    try:
        return json.dumps(
            data,
            allow_nan=False,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise RepositorySnapshotInvalidError(
            "Repository snapshot serialization failed."
        ) from exc


def normalize_snapshot(
    snapshot: RepositoryCodeSnapshot,
) -> tuple[dict, int]:
    try:
        validated = RepositoryCodeSnapshot.model_validate(
            snapshot.model_dump(mode="python")
        )
    except (ValidationError, TypeError, ValueError) as exc:
        raise RepositorySnapshotInvalidError(
            "Repository snapshot validation failed."
        ) from exc

    if len(validated.files) > MAX_FILES:
        raise RepositorySnapshotTooLargeError(
            "Repository snapshot exceeds the file-count limit."
        )

    total_source_bytes = 0

    for source_file in validated.files:
        if len(source_file.file_path) > MAX_PATH_LENGTH:
            raise RepositorySnapshotTooLargeError(
                "Repository snapshot contains an oversized path."
            )

        try:
            source_bytes = source_file.source_content.encode("utf-8")
        except UnicodeError as exc:
            raise RepositorySnapshotInvalidError(
                "Repository snapshot contains invalid source text."
            ) from exc

        file_size = len(source_bytes)

        if file_size > MAX_FILE_BYTES:
            raise RepositorySnapshotTooLargeError(
                "Repository snapshot contains an oversized file."
            )

        if file_size > MAX_TOTAL_SOURCE_BYTES - total_source_bytes:
            raise RepositorySnapshotTooLargeError(
                "Repository snapshot exceeds the total source-size limit."
            )

        total_source_bytes += file_size

        if len(source_file.source_content.splitlines()) > MAX_FILE_LINES:
            raise RepositorySnapshotTooLargeError(
                "Repository snapshot contains a file with too many lines."
            )

    bounded_skipped = [
        item.model_dump(mode="json")
        for item in validated.skipped_files[:MAX_SKIPPED_FILES]
    ]

    if len(validated.skipped_files) > MAX_SKIPPED_FILES:
        bounded_skipped.append(
            {
                "file_path": AGGREGATED_SKIPPED_PATH,
                "reason": AGGREGATED_SKIPPED_REASON,
            }
        )

    data = validated.model_dump(mode="json")
    data["skipped_files"] = bounded_skipped

    encoded = _serialized_bytes(data)

    if len(encoded) > MAX_SERIALIZED_SNAPSHOT_BYTES:
        raise RepositorySnapshotTooLargeError(
            "Repository snapshot exceeds the serialized-size limit."
        )

    return data, len(encoded)


def save_if_absent(
    db,
    snapshot: RepositoryCodeSnapshot,
) -> RepositorySnapshot:
    data, serialized_size = normalize_snapshot(snapshot)

    repository_id = str(snapshot.repository_id)
    commit_sha = snapshot.commit_sha

    existing = db.execute(
        select(RepositorySnapshot).where(
            RepositorySnapshot.repository_id == repository_id,
            RepositorySnapshot.commit_sha == commit_sha,
        )
    ).scalar_one_or_none()

    if existing is not None:
        return existing

    candidate = RepositorySnapshot(
        id=str(uuid4()),
        repository_id=repository_id,
        commit_sha=commit_sha,
        snapshot_json=data,
        serialized_size_bytes=serialized_size,
    )

    try:
        with db.begin_nested():
            db.add(candidate)
            db.flush()

        return candidate

    except IntegrityError:
        existing = db.execute(
            select(RepositorySnapshot).where(
                RepositorySnapshot.repository_id == repository_id,
                RepositorySnapshot.commit_sha == commit_sha,
            )
        ).scalar_one_or_none()

        if existing is not None:
            return existing

        raise


def load_snapshot(
    db,
    repository_id: str,
    commit_sha: str,
) -> RepositoryCodeSnapshot | None:
    row = db.execute(
        select(RepositorySnapshot).where(
            RepositorySnapshot.repository_id == repository_id,
            RepositorySnapshot.commit_sha == commit_sha,
        )
    ).scalar_one_or_none()

    if row is None:
        return None

    try:
        return RepositoryCodeSnapshot.model_validate(row.snapshot_json)
    except ValidationError as exc:
        raise RepositorySnapshotInvalidError(
            "Stored repository snapshot is invalid."
        ) from exc
