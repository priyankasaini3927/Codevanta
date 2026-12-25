from __future__ import annotations

from app.worker.bootstrap import build_worker_registry
from app.worker.registry import HandlerRegistry
from app.worker.repo_snapshot_sync_handler import RepoSnapshotSyncHandler


def test_build_worker_registry_registers_repo_snapshot_handler() -> None:
    registry = build_worker_registry()

    assert isinstance(registry, HandlerRegistry)

    handler = registry.get_handler("repo_snapshot_sync")

    assert isinstance(handler, RepoSnapshotSyncHandler)
