"""Application-level construction of executable worker handlers."""

from __future__ import annotations

from app.worker.registry import HandlerRegistry
from app.worker.repo_snapshot_sync_handler import RepoSnapshotSyncHandler


def build_worker_registry() -> HandlerRegistry:
    """Build the registry containing the application's executable handlers."""
    return HandlerRegistry(
        [
            RepoSnapshotSyncHandler(),
        ]
    )


__all__ = ["build_worker_registry"]
