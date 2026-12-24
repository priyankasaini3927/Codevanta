"""Entrypoint for ``python -m app.worker``.

The default registry is built from :mod:`app.worker.bootstrap`; callers may
inject a custom :class:`app.worker.registry.HandlerRegistry` instead. The
runtime fails closed on an empty registry rather than silently skipping jobs.
"""

from __future__ import annotations

from app.worker.bootstrap import build_default_registry
from app.worker.registry import HandlerRegistry
from app.worker.runtime import run_worker


def main(*, registry: HandlerRegistry | None = None) -> int:
    """Run the worker with an injected or default handler registry."""
    if registry is None:
        registry = build_default_registry()
    run_worker(registry=registry)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
