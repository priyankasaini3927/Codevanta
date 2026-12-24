"""Dedicated persistence limits for commit-pinned repository snapshots."""

from __future__ import annotations

from dataclasses import dataclass

_LIMIT_NAMES = (
    "max_files",
    "max_file_bytes",
    "max_source_lines",
    "max_total_source_bytes",
    "max_serialized_snapshot_bytes",
    "max_skipped_files",
)


def _require_positive_int(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


@dataclass(frozen=True)
class RepositorySnapshotPersistenceLimits:
    """Narrow Day 5 persistence bounds; global analysis limits stay unchanged."""

    max_files: int = 250
    max_file_bytes: int = 524_288
    max_source_lines: int = 50_000
    max_total_source_bytes: int = 8_388_608
    max_serialized_snapshot_bytes: int = 16_777_216
    max_skipped_files: int = 1_000

    def __post_init__(self) -> None:
        for name in _LIMIT_NAMES:
            _require_positive_int(name, getattr(self, name))


__all__ = ["RepositorySnapshotPersistenceLimits"]
