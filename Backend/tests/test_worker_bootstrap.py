"""Focused tests for the default worker handler bootstrap and registry wiring."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from app.worker import __main__ as worker_main
from app.worker import bootstrap
from app.worker.bootstrap import build_worker_registry
from app.worker.contracts import JobExecutionContext, JobExecutionResult, JobOutcome
from app.worker.registry import HandlerRegistry, HandlerRegistryError
from app.worker.repo_snapshot_sync_handler import RepoSnapshotSyncHandler


def test_build_worker_registry_registers_repo_snapshot_handler() -> None:
    registry = build_worker_registry()

    assert isinstance(registry, HandlerRegistry)
    handler = registry.get_handler("repo_snapshot_sync")
    assert isinstance(handler, RepoSnapshotSyncHandler)


def test_default_handlers_are_fresh_valid_instances() -> None:
    first = bootstrap.build_default_handlers()
    second = bootstrap.build_default_handlers()

    assert len(first) == 1
    assert isinstance(first[0], RepoSnapshotSyncHandler)
    assert first[0] is not second[0]
    assert type(first[0].job_type) is str
    assert first[0].job_type == "repo_snapshot_sync"
    assert callable(first[0].run)


def test_bootstrap_is_side_effect_free_at_import_and_construction() -> None:
    with (
        patch(
            "app.database.session.SessionLocal",
            side_effect=AssertionError("DB opened"),
        ),
        patch(
            "app.services.github_api_client.GitHubApiClient.__init__",
            side_effect=AssertionError("HTTP client constructed"),
        ),
    ):
        registry = bootstrap.build_default_registry()
        handler = registry.get_handler("repo_snapshot_sync")

    assert isinstance(handler, RepoSnapshotSyncHandler)


def test_default_registry_registers_expected_handler() -> None:
    registry = bootstrap.build_default_registry()

    assert isinstance(registry, HandlerRegistry)
    assert registry.get_handler("repo_snapshot_sync").job_type == "repo_snapshot_sync"

    with pytest.raises(HandlerRegistryError):
        registry.get_handler("analysis_run")


def test_custom_handlers_replace_defaults() -> None:
    class _AnalysisHandler:
        job_type = "analysis_run"

        def run(self, context: JobExecutionContext) -> JobExecutionResult:
            return JobExecutionResult(outcome=JobOutcome.SUCCEEDED)

    handler = _AnalysisHandler()
    registry = bootstrap.build_default_registry([handler])

    assert registry.get_handler("analysis_run") is handler

    with pytest.raises(HandlerRegistryError):
        registry.get_handler("repo_snapshot_sync")


def test_main_uses_default_registry_when_not_injected() -> None:
    with patch.object(worker_main, "run_worker") as run_worker:
        assert worker_main.main() == 0
        run_worker.assert_called_once()
        registry = run_worker.call_args.kwargs["registry"]

    assert isinstance(registry, HandlerRegistry)
    assert isinstance(
        registry.get_handler("repo_snapshot_sync"),
        RepoSnapshotSyncHandler,
    )


def test_main_preserves_injected_registry() -> None:
    registry = bootstrap.build_default_registry()

    with patch.object(worker_main, "run_worker") as run_worker:
        assert worker_main.main(registry=registry) == 0
        run_worker.assert_called_once_with(registry=registry)
