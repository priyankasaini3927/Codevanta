from __future__ import annotations

from app.worker import __main__ as worker_main
from app.worker.bootstrap import build_worker_registry
from app.worker.registry import HandlerRegistry


def test_main_builds_default_registry_and_starts_worker(monkeypatch) -> None:
    captured = {}

    def fake_run_worker(*, registry):
        captured["registry"] = registry

    monkeypatch.setattr(worker_main, "run_worker", fake_run_worker)

    result = worker_main.main()

    assert result == 0
    assert isinstance(captured["registry"], HandlerRegistry)
    assert captured["registry"].get_handler("repo_snapshot_sync") is not None


def test_main_uses_injected_registry(monkeypatch) -> None:
    registry = build_worker_registry()
    captured = {}

    def fake_run_worker(*, registry):
        captured["registry"] = registry

    monkeypatch.setattr(worker_main, "run_worker", fake_run_worker)

    result = worker_main.main(registry=registry)

    assert result == 0
    assert captured["registry"] is registry
