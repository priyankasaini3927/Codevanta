"""Entrypoint for the RepoPilot background worker."""

from __future__ import annotations

from app.worker.bootstrap import build_worker_registry
from app.worker.registry import HandlerRegistry
from app.worker.runtime import run_worker


def main(*, registry: HandlerRegistry | None = None) -> int:
    """Run the worker with an explicitly supplied or application registry."""
    configured_registry = registry if registry is not None else build_worker_registry()

    run_worker(registry=configured_registry)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
