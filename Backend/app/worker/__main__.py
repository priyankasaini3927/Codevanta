"""Entrypoint for ``python -m app.worker``.

Concrete executable handlers are injected by the caller via a
:class:`app.worker.registry.HandlerRegistry`; the runtime fails closed when
none are configured rather than silently skipping claimed jobs.
"""

from __future__ import annotations

from app.worker.registry import HandlerRegistry
from app.worker.runtime import run_worker


def main(*, registry: HandlerRegistry | None = None) -> int:
    """Run the worker with an injected handler registry."""
    if registry is None:
        raise SystemExit(
            "No worker handlers are configured; call run_worker(registry=...) "
            "with a HandlerRegistry of executable job handlers."
        )
    run_worker(registry=registry)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
