"""Architecture-boundary tests for the worker foundation.

These tests verify that worker contracts, worker errors, and the handler
registry stay pure in-memory components. They deliberately avoid repeating the
unit tests in ``test_worker_contracts.py`` and ``test_worker_registry.py``.
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from types import MappingProxyType
from unittest.mock import patch

import pytest
from app.core import job_lifecycle as lifecycle
from app.core.config import Settings
from app.core.exceptions import AppException, DatabaseError
from app.worker import contracts
from app.worker import registry as registry_module
from app.worker.contracts import (
    ClaimedJob,
    JobExecutionContext,
    JobExecutionResult,
    JobFailureClass,
    JobOutcome,
)
from app.worker.errors import (
    LeaseLostError,
    RetryableJobError,
    TerminalJobError,
    WorkerJobError,
)
from app.worker.registry import HandlerRegistry, HandlerRegistryError

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_WORKER_SOURCES = (
    _BACKEND_DIR / "app" / "worker" / "contracts.py",
    _BACKEND_DIR / "app" / "worker" / "errors.py",
    _BACKEND_DIR / "app" / "worker" / "registry.py",
)

# FastAPI itself is a legitimate transitive dependency: app.core.exceptions
# defines HTTP exception handlers. Application route modules are not.
_BLOCKED_PREFIXES: tuple[str, ...] = (
    "sqlalchemy",
    "pymysql",
    "aiomysql",
    "asyncmy",
    "app.database",
    "app.models",
    "app.services",
    "app.api",
    "app.main",
    "app.routers",
    "app.routes",
    "github",
    "PyGithub",
    "httpx",
    "requests",
    "aiohttp",
    "openai",
    "anthropic",
    "langchain",
)

_APP_MODULES_ALLOWED = frozenset(
    {
        "app",
        "app.core",
        "app.core.config",
        "app.core.exceptions",
        "app.core.job_lifecycle",
        "app.core.logging",
        "app.schemas",
        "app.schemas.common",
        "app.schemas.job",
        "app.worker",
        "app.worker.contracts",
        "app.worker.errors",
        "app.worker.registry",
    }
)

_STDLIB_AND_APPROVED = frozenset(
    {
        "__future__",
        "math",
        "re",
        "collections",
        "dataclasses",
        "datetime",
        "enum",
        "types",
        "typing",
        "uuid",
        "unicodedata",
        "pydantic",
        "app",
        "sqlalchemy",  # permitted only inside TYPE_CHECKING
    }
)

_PERSISTENCE_NAMES = frozenset(
    {"save", "commit", "flush", "persist", "delete", "update", "session", "engine"}
)

_COMBINED_IMPORTS = (
    "import app.worker.contracts\n"
    "import app.worker.errors\n"
    "import app.worker.registry"
)

_OPERATION_IMPORTS = (
    "from datetime import datetime\n"
    "import app.worker.contracts as contracts\n"
    "import app.worker.errors as errors\n"
    "import app.worker.registry as registry_module\n"
    "from app.core.config import Settings"
)

_PROBE_TEMPLATE = """\
import json
import sys

_BLOCKED = {blocked!r}
_events = []


def _audit(event, args):
    if event == "import" and args:
        name = str(args[0])
        if any(name == prefix or name.startswith(prefix + ".") for prefix in _BLOCKED):
            _events.append(name)


sys.addaudithook(_audit)

{imports}

{body}

_loaded = sorted(
    name
    for name in sys.modules
    if any(name == prefix or name.startswith(prefix + ".") for prefix in _BLOCKED)
)
_app_modules = sorted(name for name in sys.modules if name == "app" or name.startswith("app."))
print(
    "__ARCH_PROBE__"
    + json.dumps(
        {{
            "attempted": _events,
            "loaded": _loaded,
            "app_modules": _app_modules,
            "result": result,
        }}
    )
)
"""


def _probe(*, imports: str = "", body: str = "result = None") -> dict[str, object]:
    """Run ``body`` in a fresh interpreter and report its import footprint."""

    script = _PROBE_TEMPLATE.format(
        blocked=_BLOCKED_PREFIXES,
        imports=imports,
        body=body,
    )
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONSTARTUP", None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=_BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    markers = [
        line
        for line in completed.stdout.splitlines()
        if line.startswith("__ARCH_PROBE__")
    ]
    assert len(markers) == 1, completed.stdout
    payload: dict[str, object] = json.loads(markers[0][len("__ARCH_PROBE__") :])
    return payload


def _source_imports(path: Path) -> list[tuple[str, bool]]:
    """Return (module, type_only) for every import in a worker source file."""

    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    type_checking_nodes: set[int] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.If)
            and isinstance(node.test, ast.Name)
            and node.test.id == "TYPE_CHECKING"
        ):
            type_checking_nodes.update(id(child) for child in ast.walk(node))

    found: list[tuple[str, bool]] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        modules = (
            [alias.name for alias in node.names]
            if isinstance(node, ast.Import)
            else [node.module or ""]
        )
        type_only = id(node) in type_checking_nodes
        found.extend((module, type_only) for module in modules if module)
    return found


@pytest.mark.parametrize(
    "module_name",
    ["app.worker.contracts", "app.worker.errors", "app.worker.registry"],
)
def test_module_import_has_no_infrastructure_footprint(module_name: str) -> None:
    probe = _probe(imports=f"import {module_name}")

    assert probe["attempted"] == []
    assert probe["loaded"] == []
    assert set(probe["app_modules"]) <= _APP_MODULES_ALLOWED


def test_combined_worker_import_has_no_infrastructure_footprint() -> None:
    probe = _probe(imports=_COMBINED_IMPORTS)

    assert probe["attempted"] == []
    assert probe["loaded"] == []
    assert set(probe["app_modules"]) <= _APP_MODULES_ALLOWED


def test_worker_sources_only_import_approved_modules() -> None:
    for path in _WORKER_SOURCES:
        unexpected = sorted(
            module
            for module, _ in _source_imports(path)
            if module.split(".")[0] not in _STDLIB_AND_APPROVED
        )
        assert unexpected == [], f"{path.name}: {unexpected}"

        database_imports = [
            (module, type_only)
            for module, type_only in _source_imports(path)
            if module.split(".")[0]
            in {"sqlalchemy", "pymysql", "aiomysql", "asyncmy"}
        ]
        assert all(type_only for _, type_only in database_imports), path.name


def test_worker_sources_do_not_use_dynamic_imports() -> None:
    for path in _WORKER_SOURCES:
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        dynamic: list[str] = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            function = node.func
            if isinstance(function, ast.Name) and function.id in {
                "__import__",
                "eval",
                "exec",
            }:
                dynamic.append(function.id)
            if isinstance(function, ast.Attribute) and function.attr in {
                "import_module",
                "reload",
            }:
                dynamic.append(function.attr)
        assert dynamic == [], f"{path.name}: {dynamic}"


def test_contract_and_registry_operations_import_no_infrastructure() -> None:
    probe = _probe(
        imports=_OPERATION_IMPORTS,
        body="""\
class Handler:
    job_type = "analysis_run"

    def run(self, context):
        raise AssertionError("handler executed")


handler = Handler()
claimed = contracts.ClaimedJob(
    job_id="11111111-1111-4111-8111-111111111111",
    job_type="analysis_run",
    payload={
        "repository_id": "22222222-2222-4222-8222-222222222222",
        "user_id": "44444444-4444-4444-8444-444444444444",
        "commit_sha": "a" * 40,
    },
    attempts=1,
    max_attempts=3,
    lease_token="33333333-3333-4333-8333-333333333333",
    lease_expires_at=datetime(2026, 1, 1),
)
context = contracts.JobExecutionContext(
    job=claimed,
    worker_id="worker-1",
    settings=Settings(DATABASE_URL="mysql+pymysql://u:p@localhost:3306/db"),
    clock=lambda: datetime(2026, 1, 1),
    session_factory=lambda: None,
)
outcome = contracts.JobExecutionResult(outcome=contracts.JobOutcome.SUCCEEDED)
registry = registry_module.HandlerRegistry([handler])
registry.get_handler("analysis_run")
error = errors.WorkerJobError()
result = {
    "job_type": claimed.job_type,
    "worker_id": context.worker_id,
    "outcome": outcome.outcome.value,
    "handler": type(registry.get_handler("analysis_run")).__name__,
    "error_code": error.code,
}
""",
    )

    assert probe["attempted"] == []
    assert probe["loaded"] == []
    assert probe["result"] == {
        "job_type": "analysis_run",
        "worker_id": "worker-1",
        "outcome": "succeeded",
        "handler": "Handler",
        "error_code": "worker_job_error",
    }


class _RunSpyHandler:
    def __init__(self, job_type: str = "analysis_run") -> None:
        self.job_type = job_type
        self.run_calls = 0

    def run(self, context: JobExecutionContext) -> JobExecutionResult:
        self.run_calls += 1
        return JobExecutionResult(outcome=JobOutcome.SUCCEEDED)


class _InstantiationSpyHandler:
    job_type = "analysis_run"
    instantiations = 0

    def __init__(self) -> None:
        type(self).instantiations += 1

    def run(self, context: JobExecutionContext) -> JobExecutionResult:
        raise AssertionError("handler executed")


def test_registry_never_invokes_handler_run() -> None:
    handler = _RunSpyHandler()

    registry = HandlerRegistry([handler])

    assert handler.run_calls == 0
    assert registry.get_handler("analysis_run") is handler
    assert handler.run_calls == 0


def test_registry_does_not_instantiate_a_mistakenly_supplied_class() -> None:
    _InstantiationSpyHandler.instantiations = 0

    with pytest.raises(HandlerRegistryError):
        HandlerRegistry([_InstantiationSpyHandler])  # type: ignore[list-item]

    assert _InstantiationSpyHandler.instantiations == 0


def test_registry_registration_state_is_isolated_between_instances() -> None:
    repo_handler = _RunSpyHandler("repo_snapshot_sync")
    analysis_handler = _RunSpyHandler("analysis_run")

    first = HandlerRegistry([repo_handler])
    second = HandlerRegistry([analysis_handler])

    assert first.get_handler("repo_snapshot_sync") is repo_handler
    assert second.get_handler("analysis_run") is analysis_handler
    with pytest.raises(HandlerRegistryError):
        first.get_handler("analysis_run")
    with pytest.raises(HandlerRegistryError):
        second.get_handler("repo_snapshot_sync")
    assert repo_handler.run_calls == 0
    assert analysis_handler.run_calls == 0


def _claimed_job() -> ClaimedJob:
    return ClaimedJob(
        job_id="11111111-1111-4111-8111-111111111111",
        job_type="analysis_run",
        payload={
            "repository_id": "22222222-2222-4222-8222-222222222222",
            "user_id": "44444444-4444-4444-8444-444444444444",
            "commit_sha": "a" * 40,
        },
        attempts=1,
        max_attempts=3,
        lease_token="33333333-3333-4333-8333-333333333333",
        lease_expires_at=datetime(2026, 1, 1, 0, 5, 0),
    )


def _settings() -> Settings:
    return Settings(
        DATABASE_URL="mysql+pymysql://test_user:test_pass@localhost:3306/test_codevanta"
    )


def test_claimed_job_validation_runs_without_a_persistence_surface() -> None:
    with (
        patch.object(
            contracts,
            "_validate_executable_job_type",
            wraps=contracts._validate_executable_job_type,
        ) as type_spy,
        patch.object(
            contracts, "_prepare_payload", wraps=contracts._prepare_payload
        ) as payload_spy,
    ):
        job = _claimed_job()

    assert type_spy.call_count == 1
    assert payload_spy.call_count == 1
    assert isinstance(job.payload, MappingProxyType)
    assert not _PERSISTENCE_NAMES & set(dir(job))


def test_execution_context_only_holds_injected_dependencies() -> None:
    job = _claimed_job()
    settings = _settings()
    clock_calls = 0
    factory_calls = 0

    def clock() -> datetime:
        nonlocal clock_calls
        clock_calls += 1
        return datetime(2026, 1, 1)

    def factory() -> object:
        nonlocal factory_calls
        factory_calls += 1
        return object()

    context = JobExecutionContext(
        job=job,
        worker_id="worker-1",
        settings=settings,
        clock=clock,
        session_factory=factory,  # type: ignore[arg-type]
    )

    assert context.job is job
    assert context.settings is settings
    assert context.clock is clock
    assert context.session_factory is factory
    assert clock_calls == 0
    assert factory_calls == 0
    assert not _PERSISTENCE_NAMES & set(dir(context))


def test_execution_result_validation_runs_without_a_persistence_surface() -> None:
    with (
        patch.object(
            contracts, "_validate_error_code", wraps=contracts._validate_error_code
        ) as code_spy,
        patch.object(
            contracts,
            "_validate_error_message",
            wraps=contracts._validate_error_message,
        ) as message_spy,
    ):
        result = JobExecutionResult(
            outcome=JobOutcome.FAILED,
            failure_class=JobFailureClass.TERMINAL,
            error_code="safe_code",
            error_message="safe message",
        )

    assert code_spy.call_count == 1
    assert message_spy.call_count == 1
    assert not _PERSISTENCE_NAMES & set(dir(result))


def test_worker_errors_stay_independent_of_database_and_external_services() -> None:
    assert WorkerJobError.__mro__[0:2] == (WorkerJobError, AppException)
    assert not issubclass(WorkerJobError, DatabaseError)
    assert issubclass(HandlerRegistryError, ValueError)
    assert not issubclass(HandlerRegistryError, AppException)

    for error_class in (
        WorkerJobError,
        RetryableJobError,
        TerminalJobError,
        LeaseLostError,
    ):
        error = error_class()
        assert not _PERSISTENCE_NAMES & set(dir(error))
        assert not any(hasattr(error, name) for name in ("db", "session", "client"))


def test_worker_types_share_the_lifecycle_source_of_truth() -> None:
    assert contracts.EXECUTABLE_JOB_TYPES is lifecycle.EXECUTABLE_JOB_TYPES
    assert contracts.MARKER_JOB_TYPES is lifecycle.MARKER_JOB_TYPES
    assert contracts.is_executable_job_type is lifecycle.is_executable_job_type
    assert isinstance(lifecycle.EXECUTABLE_JOB_TYPES, frozenset)

    assert set(contracts._PAYLOAD_MODELS) == set(lifecycle.EXECUTABLE_JOB_TYPES)
    assert not any(
        name.endswith("JOB_TYPES") for name in vars(registry_module)
    ), "the registry must not duplicate lifecycle job-type constants"
