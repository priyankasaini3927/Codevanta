from collections import deque
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from traceback import format_exception
from types import MappingProxyType
from uuid import UUID

import pytest

from app.core.config import Settings
from app.core.exceptions import AppException
from app.core.job_lifecycle import (
    EXECUTABLE_JOB_TYPES,
    MARKER_JOB_TYPES,
    MAX_ATTEMPTS,
    validate_attempt_budget,
)
from app.schemas.job import AnalysisRunPayload, RepoSnapshotSyncPayload
from app.worker.contracts import (
    _PAYLOAD_MODELS,
    ClaimedJob,
    JobExecutionContext,
    JobExecutionResult,
    JobFailureClass,
    JobHandler,
    JobOutcome,
    _freeze_payload,
    _validate_executable_job_type,
)
from app.worker.errors import (
    LeaseLostError,
    RetryableJobError,
    TerminalJobError,
    WorkerJobError,
)

_REPOSITORY_ID = "22222222-2222-4222-8222-222222222222"
_USER_ID = "44444444-4444-4444-8444-444444444444"
_COMMIT_SHA = "a" * 40
_AUDIT_SECRET = "ghp_abcdefghijklmnopqrstuvwxyz123456"


class SelfCopy:
    """Object that would share itself through deepcopy; must be rejected."""

    def __deepcopy__(self, _memo: object) -> "SelfCopy":
        return self


class DuplicateKeys(Mapping[str, int]):
    """Mapping whose items() yields a duplicate string key."""

    def __iter__(self) -> Iterator[str]:
        return iter(("dup", "dup"))

    def __len__(self) -> int:
        return 2

    def __getitem__(self, key: str) -> int:
        return 1

    def items(self):  # type: ignore[override]
        return [("dup", 1), ("dup", 2)]


class CollidingHashJobType(str):
    """str subclass whose hash collides with a registered job_type."""

    hash_calls = 0
    eq_calls = 0

    def __hash__(self) -> int:
        type(self).hash_calls += 1
        return hash("analysis_run")

    def __eq__(self, other: object) -> bool:
        type(self).eq_calls += 1
        return other in {"analysis_run", "repo_snapshot_sync"}


class CustomEqJobType(str):
    """str subclass with permissive custom equality for registry keys."""

    hash_calls = 0
    eq_calls = 0

    def __hash__(self) -> int:
        type(self).hash_calls += 1
        return hash("analysis_run")

    def __eq__(self, other: object) -> bool:
        type(self).eq_calls += 1
        return isinstance(other, str)


def _settings() -> Settings:
    return Settings(
        DATABASE_URL="mysql+pymysql://test_user:test_pass@localhost:3306/test_codevanta"
    )


def _claimed_job(**overrides: object) -> ClaimedJob:
    base: dict[str, object] = {
        "job_id": "11111111-1111-4111-8111-111111111111",
        "job_type": "analysis_run",
        "payload": {
            "repository_id": _REPOSITORY_ID,
            "user_id": _USER_ID,
            "commit_sha": _COMMIT_SHA,
        },
        "attempts": 1,
        "max_attempts": 3,
        "lease_token": "33333333-3333-4333-8333-333333333333",
        "lease_expires_at": datetime(2026, 1, 1, 0, 5, 0),
        "correlation_id": "corr-1",
    }
    base.update(overrides)
    return ClaimedJob(**base)


@pytest.mark.parametrize(
    ("job_type", "payload"),
    [
        (
            "analysis_run",
            {
                "repository_id": _REPOSITORY_ID,
                "user_id": _USER_ID,
                "commit_sha": _COMMIT_SHA,
            },
        ),
        ("repo_snapshot_sync", {"repository_id": _REPOSITORY_ID, "user_id": _USER_ID}),
    ],
)
def test_claimed_job_accepts_registered_executable_jobs(
    job_type: str, payload: dict[str, str]
) -> None:
    job = _claimed_job(job_type=job_type, payload=payload)

    assert job.job_type in EXECUTABLE_JOB_TYPES
    assert job.job_type not in MARKER_JOB_TYPES
    assert dict(job.payload) == payload


def test_claimed_job_rejects_marker_and_unknown_job_types() -> None:
    with pytest.raises(ValueError):
        _claimed_job(job_type="github_webhook_delivery")

    with pytest.raises(ValueError):
        _claimed_job(job_type="unknown_job")

    assert "github_webhook_delivery" in MARKER_JOB_TYPES
    assert "analysis_run" in EXECUTABLE_JOB_TYPES


def test_rejects_str_subclass_with_colliding_hash_before_registry_lookup() -> None:
    CollidingHashJobType.hash_calls = 0
    CollidingHashJobType.eq_calls = 0
    value = CollidingHashJobType("repo_snapshot_sync")

    with pytest.raises(ValueError):
        _claimed_job(job_type=value)

    assert CollidingHashJobType.hash_calls == 0
    assert CollidingHashJobType.eq_calls == 0


def test_rejects_str_subclass_with_custom_eq_before_registry_lookup() -> None:
    CustomEqJobType.hash_calls = 0
    CustomEqJobType.eq_calls = 0
    value = CustomEqJobType("unknown_job")

    with pytest.raises(ValueError):
        _claimed_job(job_type=value)

    assert CustomEqJobType.hash_calls == 0
    assert CustomEqJobType.eq_calls == 0


@pytest.mark.parametrize(
    ("job_type", "payload"),
    [
        (
            "analysis_run",
            {
                "repository_id": _REPOSITORY_ID,
                "user_id": _USER_ID,
                "commit_sha": _COMMIT_SHA,
            },
        ),
        ("repo_snapshot_sync", {"repository_id": _REPOSITORY_ID, "user_id": _USER_ID}),
    ],
)
def test_executable_job_type_accepts_exact_builtin_strings(
    job_type: str, payload: dict[str, str]
) -> None:
    validated = _validate_executable_job_type(job_type)

    assert type(validated) is str
    assert validated == job_type

    job = _claimed_job(job_type=job_type, payload=payload)

    assert type(job.job_type) is str
    assert job.job_type == job_type


def test_repo_snapshot_sync_uses_repo_snapshot_payload_schema() -> None:
    assert _PAYLOAD_MODELS["repo_snapshot_sync"] is RepoSnapshotSyncPayload

    job = _claimed_job(
        job_type="repo_snapshot_sync",
        payload={"repository_id": _REPOSITORY_ID, "user_id": _USER_ID},
    )

    assert set(job.payload) == {"repository_id", "user_id"}
    assert job.payload["repository_id"] == _REPOSITORY_ID
    assert job.payload["user_id"] == _USER_ID

    with pytest.raises(ValueError):
        _claimed_job(
            job_type="repo_snapshot_sync",
            payload={
                "repository_id": _REPOSITORY_ID,
                "user_id": _USER_ID,
                "commit_sha": _COMMIT_SHA,
            },
        )


def test_analysis_run_uses_analysis_run_payload_schema() -> None:
    assert _PAYLOAD_MODELS["analysis_run"] is AnalysisRunPayload

    job = _claimed_job(
        payload={
            "repository_id": _REPOSITORY_ID,
            "user_id": _USER_ID,
            "commit_sha": "A" * 40,
        }
    )

    assert set(job.payload) == {"repository_id", "user_id", "commit_sha"}
    assert job.payload["user_id"] == _USER_ID
    assert job.payload["commit_sha"] == _COMMIT_SHA


def test_unknown_exact_builtin_job_type_fails_closed() -> None:
    value = "future_unregistered_job"

    with pytest.raises(ValueError):
        _validate_executable_job_type(value)

    with pytest.raises(ValueError):
        _claimed_job(job_type=value)


@pytest.mark.parametrize(
    "lease_token",
    [
        "not-a-uuid",
        "33333333-3333-4333-8333-333333333333-extra",
        "AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA",
        "{33333333-3333-4333-8333-333333333333}",
        "urn:uuid:33333333-3333-4333-8333-333333333333",
        UUID("33333333-3333-4333-8333-333333333333"),
    ],
)
def test_claimed_job_rejects_non_canonical_lease_tokens(lease_token: object) -> None:
    with pytest.raises(ValueError):
        _claimed_job(lease_token=lease_token)


@pytest.mark.parametrize(
    "overrides",
    [
        {"attempts": -1},
        {"attempts": 2, "max_attempts": 1},
        {"attempts": 0, "max_attempts": 0},
        {"attempts": True},
        {"attempts": 1, "max_attempts": True},
        {"attempts": 0, "max_attempts": MAX_ATTEMPTS + 1},
    ],
)
def test_claimed_job_rejects_invalid_attempt_budgets(
    overrides: dict[str, object],
) -> None:
    with pytest.raises(ValueError):
        _claimed_job(**overrides)


def test_claimed_job_accepts_exhausted_attempt_budget() -> None:
    job = _claimed_job(attempts=3, max_attempts=3)

    assert job.attempts == job.max_attempts == 3

    with pytest.raises(ValueError):
        validate_attempt_budget(4, 3)


@pytest.mark.parametrize("field", ["lease_expires_at", "available_at", "started_at"])
def test_claimed_job_rejects_timezone_aware_datetimes(field: str) -> None:
    aware = datetime(2026, 1, 1, tzinfo=UTC)

    with pytest.raises(ValueError):
        _claimed_job(**{field: aware})


def test_claimed_job_payload_is_defensively_frozen() -> None:
    payload: dict[str, object] = {
        "repository_id": _REPOSITORY_ID,
        "user_id": _USER_ID,
        "commit_sha": _COMMIT_SHA,
    }
    job = _claimed_job(payload=payload)

    payload["repository_id"] = "changed"
    assert job.payload["repository_id"] == _REPOSITORY_ID
    assert isinstance(job.payload, MappingProxyType)

    with pytest.raises(TypeError):
        job.payload["repository_id"] = "changed"  # type: ignore[index]


def test_freeze_payload_recursively_freezes_nested_json_values() -> None:
    source: dict[str, object] = {
        "outer": {"inner": [1, {"leaf": 2}]},
        "flag": True,
        "count": 1,
        "ratio": 1.5,
        "nothing": None,
    }
    frozen = _freeze_payload(source)

    source["outer"]["inner"][1]["leaf"] = 99  # type: ignore[index]
    source["ratio"] = 2.5

    assert frozen["flag"] is True
    assert frozen["count"] == 1
    assert frozen["ratio"] == 1.5
    assert frozen["nothing"] is None
    assert isinstance(frozen["outer"], MappingProxyType)
    assert isinstance(frozen["outer"]["inner"], tuple)
    assert isinstance(frozen["outer"]["inner"][1], MappingProxyType)
    assert frozen["outer"]["inner"][1]["leaf"] == 2

    with pytest.raises(TypeError):
        frozen["outer"]["inner"][1]["leaf"] = 3  # type: ignore[index]
    with pytest.raises(TypeError):
        frozen["outer"]["inner"] += (3,)  # type: ignore[index]


@pytest.mark.parametrize(
    "value",
    [bytearray(b"abc"), memoryview(b"abc"), deque([1]), SelfCopy()],
)
def test_freeze_payload_rejects_non_json_values(value: object) -> None:
    with pytest.raises(ValueError):
        _freeze_payload({"bad": value})


def test_claimed_job_rejects_custom_object_in_payload() -> None:
    payload = {
        "repository_id": _REPOSITORY_ID,
        "user_id": _USER_ID,
        "commit_sha": _COMMIT_SHA,
        "bad": SelfCopy(),
    }

    with pytest.raises(ValueError):
        _claimed_job(payload=payload)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_freeze_payload_rejects_non_finite_floats(value: float) -> None:
    with pytest.raises(ValueError):
        _freeze_payload({"bad": value})


@pytest.mark.parametrize("key", [1, True, b"key", ("tuple",)])
def test_freeze_payload_rejects_non_string_keys(key: object) -> None:
    with pytest.raises(ValueError):
        _freeze_payload({key: "value"})


def test_freeze_payload_rejects_duplicate_keys() -> None:
    with pytest.raises(ValueError, match="duplicate"):
        _freeze_payload(DuplicateKeys())


@pytest.mark.parametrize(
    "key",
    ["api_key", "apikey", "token", "secret", "password", "authorization", "credential"],
)
def test_freeze_payload_rejects_secret_shaped_keys(key: str) -> None:
    with pytest.raises(ValueError):
        _freeze_payload({key: "plain-value"})


@pytest.mark.parametrize(
    ("job_type", "payload"),
    [
        ("analysis_run", {"repository_id": _REPOSITORY_ID, "user_id": _USER_ID}),
        (
            "analysis_run",
            {"repository_id": _REPOSITORY_ID, "user_id": _USER_ID, "commit_sha": "xyz"},
        ),
        (
            "analysis_run",
            {
                "repository_id": _REPOSITORY_ID,
                "user_id": _USER_ID,
                "commit_sha": _COMMIT_SHA,
                "extra": "x",
            },
        ),
        (
            "analysis_run",
            {"repository_id": _REPOSITORY_ID, "commit_sha": _COMMIT_SHA},
        ),
        ("repo_snapshot_sync", {"repository_id": "not-a-uuid", "user_id": _USER_ID}),
        ("repo_snapshot_sync", {"repository_id": _REPOSITORY_ID}),
        (
            "repo_snapshot_sync",
            {"repository_id": _REPOSITORY_ID, "user_id": "not-a-uuid"},
        ),
        (
            "repo_snapshot_sync",
            {
                "repository_id": _REPOSITORY_ID,
                "user_id": "BBBBBBBB-BBBB-4BBB-8BBB-BBBBBBBBBBBB",
            },
        ),
        ("repo_snapshot_sync", {"repository_id": _REPOSITORY_ID, "user_id": 123}),
    ],
)
def test_claimed_job_revalidates_registered_payload_schema(
    job_type: str, payload: dict[str, object]
) -> None:
    with pytest.raises(ValueError):
        _claimed_job(job_type=job_type, payload=payload)


def test_claimed_job_uses_registered_schema_output() -> None:
    job = _claimed_job(
        payload={
            "repository_id": _REPOSITORY_ID,
            "user_id": _USER_ID,
            "commit_sha": "A" * 40,
        }
    )

    assert job.payload["user_id"] == _USER_ID
    assert job.payload["commit_sha"] == _COMMIT_SHA


@pytest.mark.parametrize(
    "correlation_id",
    ["corr-1", "corr-1.alpha:A", "a" * 100],
)
def test_claimed_job_accepts_safe_correlation_ids(correlation_id: str) -> None:
    job = _claimed_job(correlation_id=correlation_id)

    assert job.correlation_id == correlation_id


@pytest.mark.parametrize(
    "correlation_id",
    [
        "",
        "line\nbreak",
        "nul\u0000",
        "esc\u001b",
        "del\u007f",
        "c1\u0085x",
        "bidi\u202e",
        "bidi\u2066",
        "a" * 101,
    ],
)
def test_claimed_job_rejects_unsafe_correlation_ids(correlation_id: str) -> None:
    with pytest.raises(ValueError):
        _claimed_job(correlation_id=correlation_id)


def test_job_execution_context_accepts_valid_values() -> None:
    job = _claimed_job()
    settings = _settings()
    now = datetime(2026, 1, 1, 0, 0, 0)
    factory_calls = 0

    def factory() -> object:
        nonlocal factory_calls
        factory_calls += 1
        return object()

    context = JobExecutionContext(
        job=job,
        worker_id="worker-1",
        settings=settings,
        clock=lambda: now,
        session_factory=factory,  # type: ignore[arg-type]
    )

    assert context.job == job
    assert context.worker_id == "worker-1"
    assert context.clock() == now
    assert callable(context.session_factory)
    assert factory_calls == 0


@pytest.mark.parametrize(
    "overrides",
    [
        {"job": object()},
        {"worker_id": ""},
        {"worker_id": "bad id"},
        {"settings": object()},
        {"clock": "not-callable"},
        {"session_factory": "not-callable"},
    ],
)
def test_job_execution_context_rejects_invalid_values(
    overrides: dict[str, object],
) -> None:
    base: dict[str, object] = {
        "job": _claimed_job(),
        "worker_id": "worker-1",
        "settings": _settings(),
        "clock": lambda: datetime(2026, 1, 1),
        "session_factory": lambda: object(),
    }
    base.update(overrides)

    with pytest.raises(ValueError):
        JobExecutionContext(**base)


def test_job_execution_result_accepts_success() -> None:
    result = JobExecutionResult(outcome=JobOutcome.SUCCEEDED)

    assert result.outcome == JobOutcome.SUCCEEDED
    assert result.failure_class is None
    assert result.error_code is None
    assert result.error_message is None


def test_job_execution_result_accepts_failed() -> None:
    result = JobExecutionResult(
        outcome=JobOutcome.FAILED,
        failure_class=JobFailureClass.RETRYABLE,
        error_code="analysis_timeout",
        error_message="Analysis execution timed out.",
    )

    assert result.outcome == JobOutcome.FAILED
    assert result.failure_class == JobFailureClass.RETRYABLE
    assert result.error_code == "analysis_timeout"


@pytest.mark.parametrize(
    "overrides",
    [
        {"outcome": JobOutcome.FAILED},
        {
            "outcome": JobOutcome.FAILED,
            "failure_class": JobFailureClass.TERMINAL,
            "error_code": "safe_code",
        },
        {
            "outcome": JobOutcome.SUCCEEDED,
            "failure_class": JobFailureClass.TERMINAL,
            "error_code": "safe_code",
            "error_message": "safe message",
        },
        {"outcome": JobOutcome.SUCCEEDED, "error_code": "safe_code"},
        {"outcome": JobOutcome.SUCCEEDED, "error_code": "", "error_message": ""},
        {"outcome": "succeeded"},
        {
            "outcome": JobOutcome.FAILED,
            "failure_class": "retryable",
            "error_code": "safe_code",
            "error_message": "safe message",
        },
    ],
)
def test_job_execution_result_rejects_invalid_outcomes(
    overrides: dict[str, object],
) -> None:
    with pytest.raises(ValueError):
        JobExecutionResult(**overrides)


@pytest.mark.parametrize(
    "error_code",
    ["UPPER", "Bad-Code", "has space", "token_value", " ", "a" * 101],
)
def test_job_execution_result_rejects_invalid_error_codes(error_code: str) -> None:
    with pytest.raises(ValueError):
        JobExecutionResult(
            outcome=JobOutcome.FAILED,
            failure_class=JobFailureClass.TERMINAL,
            error_code=error_code,
            error_message="safe message",
        )


@pytest.mark.parametrize(
    "error_message", ["", "   ", "line\nbreak", "carriage\rreturn"]
)
def test_job_execution_result_rejects_empty_and_multiline_messages(
    error_message: str,
) -> None:
    with pytest.raises(ValueError):
        JobExecutionResult(
            outcome=JobOutcome.FAILED,
            failure_class=JobFailureClass.TERMINAL,
            error_code="safe_code",
            error_message=error_message,
        )


@pytest.mark.parametrize(
    "error_message",
    [
        "safe\u0000value",
        "safe\u001bvalue",
        "safe\u007fvalue",
        "safe\u0085value",
        "safe\u202evalue",
        "safe\u2066value",
    ],
)
def test_job_execution_result_rejects_control_characters(error_message: str) -> None:
    with pytest.raises(ValueError):
        JobExecutionResult(
            outcome=JobOutcome.FAILED,
            failure_class=JobFailureClass.TERMINAL,
            error_code="safe_code",
            error_message=error_message,
        )


def test_job_execution_result_accepts_ordinary_space_and_tab() -> None:
    result = JobExecutionResult(
        outcome=JobOutcome.FAILED,
        failure_class=JobFailureClass.TERMINAL,
        error_code="safe_code",
        error_message="safe\tmessage with space",
    )

    assert result.error_message == "safe\tmessage with space"


def test_job_execution_result_rejects_secret_message_without_echo() -> None:
    with pytest.raises(ValueError) as exc:
        JobExecutionResult(
            outcome=JobOutcome.FAILED,
            failure_class=JobFailureClass.TERMINAL,
            error_code="safe_code",
            error_message="token=" + _AUDIT_SECRET,
        )

    assert _AUDIT_SECRET not in str(exc.value)


@pytest.mark.parametrize(
    ("error_cls", "expected_code"),
    [
        (WorkerJobError, "worker_job_error"),
        (RetryableJobError, "worker_job_retryable"),
        (TerminalJobError, "worker_job_terminal"),
        (LeaseLostError, "worker_lease_lost"),
    ],
)
def test_worker_error_defaults_and_inheritance(
    error_cls: type[WorkerJobError], expected_code: str
) -> None:
    exc = error_cls()

    assert isinstance(exc, WorkerJobError)
    assert isinstance(exc, AppException)
    assert exc.status_code == 500
    assert exc.code == expected_code
    assert exc.message == error_cls.message


def test_worker_errors_accept_safe_custom_values() -> None:
    retryable = RetryableJobError(
        "Temporary upstream timeout.", code="upstream_timeout"
    )
    terminal = TerminalJobError("Payload is not supported.", code="payload_invalid")

    assert retryable.code == "upstream_timeout"
    assert retryable.message == "Temporary upstream timeout."
    assert terminal.code == "payload_invalid"


@pytest.mark.parametrize(
    "message",
    [
        "safe\u0000value",
        "safe\u001bvalue",
        "safe\u007fvalue",
        "safe\u0085value",
        "safe\u202evalue",
        "safe\u2066value",
        "line\nbreak",
    ],
)
def test_worker_errors_reject_unsafe_control_characters(message: str) -> None:
    with pytest.raises(ValueError):
        TerminalJobError(message, code="safe_code")


@pytest.mark.parametrize(
    "code", ["UPPER", "Bad-Code", "has space", "token_value", "a" * 101]
)
def test_worker_errors_reject_unsafe_codes(code: str) -> None:
    with pytest.raises(ValueError):
        RetryableJobError("Temporary upstream timeout.", code=code)


def test_worker_errors_reject_secret_messages_without_echo() -> None:
    with pytest.raises(ValueError) as exc:
        TerminalJobError("leaked " + _AUDIT_SECRET)

    assert _AUDIT_SECRET not in str(exc.value)


def test_worker_error_validation_suppresses_secret_bearing_context() -> None:
    try:
        raise RuntimeError("upstream failed with " + _AUDIT_SECRET)
    except RuntimeError:
        with pytest.raises(ValueError) as caught:
            RetryableJobError(
                "upstream failed with " + _AUDIT_SECRET, code="upstream_failed"
            )

    exc = caught.value
    rendered = "".join(format_exception(exc))

    assert _AUDIT_SECRET not in str(exc)
    assert _AUDIT_SECRET not in rendered
    # ``from None`` suppresses the context in rendered tracebacks; it does not
    # delete the object referenced by ``__context__``.
    assert exc.__context__ is not None
    assert exc.__suppress_context__ is True
    assert exc.__cause__ is None


def test_job_handler_protocol_is_structural() -> None:
    class Handler:
        job_type = "analysis_run"

        def run(self, context: JobExecutionContext) -> JobExecutionResult:
            return JobExecutionResult(outcome=JobOutcome.SUCCEEDED)

    handler: JobHandler = Handler()
    result = handler.run(
        JobExecutionContext(
            job=_claimed_job(),
            worker_id="worker-1",
            settings=_settings(),
            clock=lambda: datetime(2026, 1, 1),
            session_factory=lambda: object(),  # type: ignore[arg-type]
        )
    )

    assert isinstance(result, JobExecutionResult)
    assert result.outcome == JobOutcome.SUCCEEDED
