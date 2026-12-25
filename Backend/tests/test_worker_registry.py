from dataclasses import FrozenInstanceError
from types import MappingProxyType

import pytest

from app.worker.contracts import JobExecutionContext, JobExecutionResult, JobHandler
from app.worker.registry import HandlerRegistry, HandlerRegistryError

_SECURITY_SENTINEL = "ghp_abcdefghijklmnopqrstuvwxyz123456"


class _RepoHandler:
    job_type = "repo_snapshot_sync"

    def run(self, context: JobExecutionContext) -> JobExecutionResult:
        raise AssertionError("registry must never invoke handler.run")


class _AnalysisHandler:
    job_type = "analysis_run"

    def run(self, context: JobExecutionContext) -> JobExecutionResult:
        raise AssertionError("registry must never invoke handler.run")


class _ConfigurableHandler:
    """Same handler type with configurable job_type, for duplicate-type tests."""

    def __init__(self, job_type: object) -> None:
        self.job_type = job_type

    def run(self, context: JobExecutionContext) -> JobExecutionResult:
        raise AssertionError("registry must never invoke handler.run")


class _DuplicateRepoHandler:
    job_type = "repo_snapshot_sync"

    def run(self, context: JobExecutionContext) -> JobExecutionResult:
        raise AssertionError("registry must never invoke handler.run")


class _MissingRun:
    job_type = "analysis_run"


class _NonCallableRun:
    job_type = "analysis_run"
    run = "not-callable"


class _MissingJobType:
    def run(self, context: JobExecutionContext) -> JobExecutionResult:
        raise AssertionError("registry must never invoke handler.run")


class _CountingHandler:
    """Records construction so the registry cannot silently instantiate it."""

    instances = 0

    def __init__(self) -> None:
        type(self).instances += 1
        self.job_type = "analysis_run"

    def run(self, context: JobExecutionContext) -> JobExecutionResult:
        raise AssertionError("registry must never invoke handler.run")


class CollidingHashJobType(str):
    """str subclass whose hash collides with a registered executable type."""

    hash_calls = 0
    eq_calls = 0

    def __hash__(self) -> int:
        type(self).hash_calls += 1
        return hash("analysis_run")

    def __eq__(self, other: object) -> bool:
        type(self).eq_calls += 1
        return other in {"repo_snapshot_sync", "analysis_run"}


class CustomEqJobType(str):
    """str subclass with permissive equality for registry keys."""

    hash_calls = 0
    eq_calls = 0

    def __hash__(self) -> int:
        type(self).hash_calls += 1
        return hash("analysis_run")

    def __eq__(self, other: object) -> bool:
        type(self).eq_calls += 1
        return isinstance(other, str)


def test_registers_repo_snapshot_sync_handler() -> None:
    handler = _RepoHandler()

    registry = HandlerRegistry([handler])

    assert registry.get_handler("repo_snapshot_sync") is handler


def test_registers_analysis_run_handler() -> None:
    handler = _AnalysisHandler()

    registry = HandlerRegistry([handler])

    assert registry.get_handler("analysis_run") is handler


def test_lookup_returns_exact_registered_handler_instances() -> None:
    repo_handler = _RepoHandler()
    analysis_handler = _AnalysisHandler()
    registry = HandlerRegistry([repo_handler, analysis_handler])

    assert registry.get_handler("repo_snapshot_sync") is repo_handler
    assert registry.get_handler("analysis_run") is analysis_handler


@pytest.mark.parametrize("job_type", ["future_job", "analysis_run ", "ANALYSIS_RUN"])
def test_rejects_unknown_job_type(job_type: str) -> None:
    with pytest.raises(HandlerRegistryError):
        HandlerRegistry([_ConfigurableHandler(job_type)])

    registry = HandlerRegistry([_AnalysisHandler()])
    with pytest.raises(HandlerRegistryError):
        registry.get_handler(job_type)


@pytest.mark.parametrize(
    "job_type", ["github_webhook_delivery", "github_installation_claim"]
)
def test_rejects_marker_job_type(job_type: str) -> None:
    with pytest.raises(HandlerRegistryError):
        HandlerRegistry([_ConfigurableHandler(job_type)])

    registry = HandlerRegistry([_AnalysisHandler()])
    with pytest.raises(HandlerRegistryError):
        registry.get_handler(job_type)


def test_rejects_duplicate_job_type_registration() -> None:
    with pytest.raises(HandlerRegistryError):
        HandlerRegistry([_RepoHandler(), _DuplicateRepoHandler()])


def test_rejects_duplicate_handler_type_registration() -> None:
    first = _ConfigurableHandler("repo_snapshot_sync")
    second = _ConfigurableHandler("analysis_run")

    with pytest.raises(HandlerRegistryError):
        HandlerRegistry([first, second])

    with pytest.raises(HandlerRegistryError):
        HandlerRegistry([first, first])


@pytest.mark.parametrize(
    "handler",
    [
        None,
        object(),
        "handler",
        123,
        b"handler",
        _RepoHandler,
        {"job_type": "analysis_run"},
    ],
)
def test_rejects_invalid_handler_objects(handler: object) -> None:
    with pytest.raises(HandlerRegistryError):
        HandlerRegistry([handler])  # type: ignore[list-item]


@pytest.mark.parametrize(
    "handler", [_MissingRun(), _NonCallableRun(), _MissingJobType()]
)
def test_rejects_missing_or_non_callable_run(handler: object) -> None:
    with pytest.raises(HandlerRegistryError):
        HandlerRegistry([handler])  # type: ignore[list-item]


def test_rejects_empty_handler_collection() -> None:
    with pytest.raises(HandlerRegistryError):
        HandlerRegistry([])

    with pytest.raises(HandlerRegistryError):
        HandlerRegistry(iter(()))

    with pytest.raises(HandlerRegistryError):
        HandlerRegistry(None)  # type: ignore[arg-type]


def test_registry_is_immutable() -> None:
    original = [_RepoHandler()]
    handler = original[0]
    registry = HandlerRegistry(original)

    assert isinstance(registry._handlers, MappingProxyType)
    assert not hasattr(registry, "handlers")

    original.clear()
    assert registry.get_handler("repo_snapshot_sync") is handler

    with pytest.raises(TypeError):
        registry._handlers["analysis_run"] = _AnalysisHandler()  # type: ignore[index]

    with pytest.raises(FrozenInstanceError):
        registry._handlers = {}  # type: ignore[misc]

    with pytest.raises(FrozenInstanceError):
        registry.extra = object()  # type: ignore[attr-defined]


def test_registries_do_not_share_class_level_state() -> None:
    first = HandlerRegistry([_RepoHandler()])
    second = HandlerRegistry([_RepoHandler()])

    assert first._handlers is not second._handlers


@pytest.mark.parametrize(
    "job_type",
    [
        "",
        " ",
        None,
        123,
        True,
        1.5,
        b"analysis_run",
        ("analysis_run",),
        {"analysis_run"},
        "github_webhook_delivery",
        "future_job",
    ],
)
def test_rejects_invalid_lookup_inputs(job_type: object) -> None:
    registry = HandlerRegistry([_RepoHandler(), _AnalysisHandler()])

    with pytest.raises(HandlerRegistryError):
        registry.get_handler(job_type)


@pytest.mark.parametrize(
    ("cls", "text"),
    [
        (CollidingHashJobType, "repo_snapshot_sync"),
        (CustomEqJobType, "unknown_job"),
    ],
)
def test_registration_rejects_malicious_str_subclass_before_hash_or_eq(
    cls: type[str], text: str
) -> None:
    cls.hash_calls = 0  # type: ignore[attr-defined]
    cls.eq_calls = 0  # type: ignore[attr-defined]
    handler = _ConfigurableHandler(cls(text))

    with pytest.raises(HandlerRegistryError):
        HandlerRegistry([handler])

    assert cls.hash_calls == 0  # type: ignore[attr-defined]
    assert cls.eq_calls == 0  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("cls", "text"),
    [
        (CollidingHashJobType, "repo_snapshot_sync"),
        (CustomEqJobType, "unknown_job"),
    ],
)
def test_lookup_rejects_malicious_str_subclass_before_hash_or_eq(
    cls: type[str], text: str
) -> None:
    registry = HandlerRegistry([_RepoHandler(), _AnalysisHandler()])
    cls.hash_calls = 0  # type: ignore[attr-defined]
    cls.eq_calls = 0  # type: ignore[attr-defined]

    with pytest.raises(HandlerRegistryError):
        registry.get_handler(cls(text))

    assert cls.hash_calls == 0  # type: ignore[attr-defined]
    assert cls.eq_calls == 0  # type: ignore[attr-defined]


def test_job_handler_protocol_is_structural_and_not_inherited() -> None:
    handler: JobHandler = _RepoHandler()

    assert JobHandler not in type(handler).__mro__
    assert callable(handler.run)

    registry = HandlerRegistry([handler])

    assert registry.get_handler("repo_snapshot_sync") is handler


def test_registry_does_not_instantiate_handlers() -> None:
    _CountingHandler.instances = 0
    handler = _CountingHandler()
    assert _CountingHandler.instances == 1

    registry = HandlerRegistry([handler])
    assert registry.get_handler("analysis_run") is handler
    assert _CountingHandler.instances == 1


def test_configuration_errors_are_fixed_and_do_not_echo_input() -> None:
    with pytest.raises(HandlerRegistryError) as caught:
        HandlerRegistry([_ConfigurableHandler(_SECURITY_SENTINEL)])

    assert _SECURITY_SENTINEL not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__ is True
