"""Default handler registry construction for the executable worker.

This module is deliberately side-effect-free at import time: it constructs no
database sessions, GitHub clients, HTTP transports, or network connections.
Callers may inject a custom handler iterable for tests or future handler sets.
"""

from __future__ import annotations

from collections.abc import Iterable

from app.worker.analysis_run_handler import AnalysisRunHandler
from app.worker.contracts import JobHandler
from app.worker.registry import HandlerRegistry
from app.worker.repo_snapshot_sync_handler import RepoSnapshotSyncHandler


def build_default_handlers() -> list[JobHandler]:
    """Return fresh default handler instances without external I/O."""

    return [RepoSnapshotSyncHandler(), AnalysisRunHandler()]


def build_default_registry(
    handlers: Iterable[JobHandler] | None = None,
) -> HandlerRegistry:
    """Build a HandlerRegistry with defaults or caller-supplied handlers."""

    return HandlerRegistry(build_default_handlers() if handlers is None else handlers)


def build_worker_registry() -> HandlerRegistry:
    """Build the application's default executable worker registry."""

    return build_default_registry()


__all__ = [
    "build_default_handlers",
    "build_default_registry",
    "build_worker_registry",
]
