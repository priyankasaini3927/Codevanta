"""Tests for bounded Ruff/Bandit subprocess execution and normalization."""

from __future__ import annotations

import subprocess
import textwrap
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from app.core.analysis_config import (
    AIProviderConfig,
    AnalysisConfig,
    AnalysisLimits,
    StaticToolConfig,
)
from app.schemas.analysis import RawFinding
from app.services import finding_pipeline as finding_pipeline_module
from app.services import static_analysis_service as static_module
from app.services.ai_provider import NoopProvider
from app.services.analysis_input_service import bind_analysis_input
from app.services.code_analysis_service import CodeAnalysisService
from app.services.code_understanding_service import CodeUnderstandingService
from app.services.static_analysis_service import (
    StaticAnalysisError,
    StaticAnalysisService,
    ToolInvocationResult,
    _bandit_argv,
    _bounded_reader,
    _invoke_tool,
    _ruff_argv,
    normalize_bandit_json,
    normalize_ruff_json,
)

REPOSITORY_ID = "11111111-1111-1111-1111-111111111111"
COMMIT_SHA = "a" * 40
GITHUB_REPO_ID = 424242


class FakeStream:
    def __init__(self, reads: tuple[bytes, ...] = ()) -> None:
        self.reads = list(reads)
        self.writes: list[bytes] = []
        self.closed = False

    def read(self, size: int = -1) -> bytes:
        if not self.reads:
            return b""
        chunk = self.reads.pop(0)
        return chunk[:size] if size > 0 else chunk

    def write(self, data: bytes) -> int:
        self.writes.append(bytes(data))
        return len(data)

    def flush(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


class FakeProcess:
    def __init__(self) -> None:
        self.stdin = FakeStream()
        self.stdout = FakeStream((b"[]",))
        self.stderr = FakeStream()
        self.returncode: int | None = None
        self.poll_count = 0
        self.killed = False

    def poll(self) -> int | None:
        if self.poll_count < 2:
            self.poll_count += 1
            return None
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        if self.returncode is None:
            self.returncode = 0
        return self.returncode

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9


class CleanupTimeoutProcess(FakeProcess):
    def wait(self, timeout: float | None = None) -> int:
        if self.returncode is not None:
            raise subprocess.TimeoutExpired("fake-tool", timeout or 0)
        return super().wait(timeout)


def make_snapshot(source: str = "print(1)\n") -> object:
    from app.schemas.repository_code import RepositoryCodeSnapshot, RepositorySourceFile

    normalized = textwrap.dedent(source)
    file = RepositorySourceFile(
        repository_id=REPOSITORY_ID,
        github_repo_id=GITHUB_REPO_ID,
        repository_name="codevanta-test",
        commit_sha=COMMIT_SHA,
        file_path="pkg/a.py",
        file_name="a.py",
        file_extension=".py",
        detected_language="Python",
        file_size=len(normalized.encode("utf-8")),
        source_content=normalized,
        directory_hierarchy=["pkg"],
    )
    return RepositoryCodeSnapshot(
        repository_id=REPOSITORY_ID,
        github_repo_id=GITHUB_REPO_ID,
        repository_name="codevanta-test",
        repository_full_name="acme/codevanta-test",
        commit_sha=COMMIT_SHA,
        files=[file],
        skipped_files=[],
        total_tree_entries=3,
        selected_file_count=1,
        retrieved_file_count=1,
    )


def make_bound_input(source: str = "print(1)\n") -> object:
    snapshot = make_snapshot(source)
    understanding = CodeUnderstandingService().understand_repository_code(snapshot)
    return bind_analysis_input(snapshot, understanding, AnalysisLimits())


def make_config() -> AnalysisConfig:
    return AnalysisConfig(
        limits=AnalysisLimits(),
        static=StaticToolConfig(),
        ai=AIProviderConfig(),
    )


def test_ruff_argv_is_fixed_isolated_and_reads_stdin() -> None:
    argv = _ruff_argv(StaticToolConfig(), "pkg/a.py")

    assert argv == [
        "ruff",
        "check",
        "--isolated",
        "--no-cache",
        "--output-format",
        "json",
        "--target-version",
        "py314",
        "--select",
        "E4,E7,E9,F,B,S",
        "--stdin-filename",
        "pkg/a.py",
        "-",
    ]
    assert "--config" not in argv
    assert "print(1)" not in argv


def test_bandit_argv_reads_stdin_with_json_output() -> None:
    argv = _bandit_argv(StaticToolConfig())

    assert argv[0] == "bandit"
    assert argv[-1] == "-"
    assert "json" in argv
    assert "--configfile" not in argv


def test_normalize_ruff_json_redacts_evidence_and_maps_categories() -> None:
    findings, issues = normalize_ruff_json(
        [
            {
                "code": "S105",
                "message": "hardcoded password detected",
                "location": {"row": 1},
            }
        ],
        "pkg/a.py",
        'password="supersecret123"\n',
        AnalysisLimits(),
    )

    assert issues == []
    assert len(findings) == 1
    finding = findings[0]
    assert finding.source == "ruff"
    assert finding.rule_id == "S105"
    assert finding.severity == "high"
    assert finding.category == "security"
    assert "supersecret123" not in finding.evidence_excerpt_redacted
    assert finding.evidence_digest


def test_normalize_bandit_json_redacts_tool_code_snippets() -> None:
    findings, issues = normalize_bandit_json(
        {
            "results": [
                {
                    "test_id": "B105",
                    "issue_text": "hardcoded password string",
                    "line_number": 1,
                    "issue_severity": "MEDIUM",
                    "issue_confidence": "HIGH",
                    "code": 'token = "ghp_abcdefghijklmnopqrstuvwxyz0123456789"',
                }
            ],
            "errors": [],
        },
        "pkg/a.py",
        "placeholder\n",
        AnalysisLimits(),
    )

    assert issues == []
    assert len(findings) == 1
    finding = findings[0]
    assert finding.source == "bandit"
    assert finding.severity == "medium"
    assert finding.confidence == "high"
    assert (
        "ghp_abcdefghijklmnopqrstuvwxyz0123456789"
        not in finding.evidence_excerpt_redacted
    )


def test_normalize_bandit_json_redacts_triple_quoted_code_snippets() -> None:
    raw_value = "supersecret123"
    findings, issues = normalize_bandit_json(
        {
            "results": [
                {
                    "test_id": "B105",
                    "issue_text": "hardcoded password string",
                    "line_number": 1,
                    "issue_severity": "MEDIUM",
                    "issue_confidence": "HIGH",
                    "code": f'API_KEY = """{raw_value}"""',
                }
            ],
            "errors": [],
        },
        "pkg/a.py",
        "placeholder\n",
        AnalysisLimits(),
    )

    assert issues == []
    assert len(findings) == 1
    evidence = findings[0].evidence_excerpt_redacted
    assert raw_value not in evidence
    assert '"' * 3 not in evidence
    assert "<redacted>" in evidence


@pytest.mark.parametrize(
    ("code", "fragments"),
    [
        (
            "password=(supersecret\n123456), host=example.com",
            ("supersecret", "123456"),
        ),
        (
            "password=(outer(\ninner)tail), host=example.com",
            ("outer", "inner", "tail"),
        ),
        (
            'password=("first \\"quoted\\"\nsecond"), host=example.com',
            ("first", "quoted", "second"),
        ),
    ],
)
def test_normalize_bandit_json_redacts_multiline_parenthesized_evidence(
    code: str,
    fragments: tuple[str, ...],
) -> None:
    findings, issues = normalize_bandit_json(
        {
            "results": [
                {
                    "test_id": "B105",
                    "issue_text": "hardcoded password string",
                    "line_number": 1,
                    "issue_severity": "MEDIUM",
                    "issue_confidence": "HIGH",
                    "code": code,
                }
            ],
            "errors": [],
        },
        "pkg/a.py",
        "placeholder\n",
        AnalysisLimits(),
    )

    assert issues == []
    assert len(findings) == 1
    evidence = findings[0].evidence_excerpt_redacted
    assert "<redacted>" in evidence
    for fragment in fragments:
        assert fragment not in evidence
    assert "host=example.com" in evidence


_BOUNDARY = 9 + finding_pipeline_module._MAX_VALUE_SCAN_CHARS
_BOUNDARY_HEAD = "SECRET_HEAD_112233"
_BOUNDARY_SPAN = "SECRET_SPANS_445566"
_BOUNDARY_TAIL = "TAIL_AFTER_BOUND_778899"
_BOUNDARY_HOST = "\nhost=example.com"


def _boundary_code(
    *,
    close_index: int,
    prefix: str = "password=(",
    close: str = ")",
    segments: tuple[tuple[int, str], ...] = (),
    newlines: tuple[int, ...] = (),
) -> str:
    buffer = ["F"] * (close_index + len(close) + len(_BOUNDARY_HOST))
    buffer[0 : len(prefix)] = list(prefix)
    for index, value in segments:
        buffer[index : index + len(value)] = list(value)
    for index in newlines:
        buffer[index] = "\n"
    return "".join(buffer[:close_index]) + close + _BOUNDARY_HOST


@pytest.mark.parametrize(
    ("code", "fragments"),
    [
        (
            _boundary_code(
                close_index=_BOUNDARY + 1 + len(_BOUNDARY_TAIL),
                segments=((10, _BOUNDARY_HEAD), (_BOUNDARY + 1, _BOUNDARY_TAIL)),
                newlines=(_BOUNDARY,),
            ),
            (_BOUNDARY_HEAD, _BOUNDARY_TAIL, "TAIL_AFTER", "778899"),
        ),
        (
            _boundary_code(
                prefix="password=(((",
                close=")))",
                close_index=_BOUNDARY + 1 + len(_BOUNDARY_TAIL),
                segments=((12, _BOUNDARY_HEAD), (_BOUNDARY + 1, _BOUNDARY_TAIL)),
                newlines=(_BOUNDARY,),
            ),
            (_BOUNDARY_HEAD, _BOUNDARY_TAIL, "TAIL_AFTER", "778899"),
        ),
        (
            _boundary_code(
                close_index=_BOUNDARY - 6 + len(_BOUNDARY_SPAN),
                segments=((10, _BOUNDARY_HEAD), (_BOUNDARY - 6, _BOUNDARY_SPAN)),
            ),
            (_BOUNDARY_HEAD, _BOUNDARY_SPAN, "SPANS_445566"),
        ),
        (
            _boundary_code(
                close_index=_BOUNDARY + 1 + len(_BOUNDARY_TAIL),
                segments=(
                    (10, _BOUNDARY_HEAD),
                    (_BOUNDARY - 1, "\r"),
                    (_BOUNDARY + 1, _BOUNDARY_TAIL),
                ),
                newlines=(_BOUNDARY,),
            ),
            (_BOUNDARY_HEAD, _BOUNDARY_TAIL, "TAIL_AFTER", "778899"),
        ),
        (
            _boundary_code(
                close_index=_BOUNDARY + 1,
                segments=((10, _BOUNDARY_HEAD),),
            ),
            (_BOUNDARY_HEAD,),
        ),
    ],
)
def test_normalize_bandit_json_redacts_boundary_crossing_evidence(
    code: str,
    fragments: tuple[str, ...],
) -> None:
    findings, issues = normalize_bandit_json(
        {
            "results": [
                {
                    "test_id": "B105",
                    "issue_text": "hardcoded password string",
                    "line_number": 1,
                    "issue_severity": "MEDIUM",
                    "issue_confidence": "HIGH",
                    "code": code,
                }
            ],
            "errors": [],
        },
        "pkg/a.py",
        "placeholder\n",
        AnalysisLimits(),
    )

    assert issues == []
    assert len(findings) == 1
    evidence = findings[0].evidence_excerpt_redacted
    assert "<redacted>" in evidence
    for fragment in fragments:
        assert fragment not in evidence


def test_normalizers_fail_closed_on_invalid_structures() -> None:
    with pytest.raises(StaticAnalysisError):
        normalize_ruff_json({"not": "a list"}, "pkg/a.py", "pass\n", AnalysisLimits())
    with pytest.raises(StaticAnalysisError):
        normalize_bandit_json(
            {"results": [], "errors": [{"reason": "parse error"}]},
            "pkg/a.py",
            "pass\n",
            AnalysisLimits(),
        )


def test_bounded_reader_caps_output_and_signals_overflow() -> None:
    sink = bytearray()
    overflow = static_module.threading.Event()

    _bounded_reader(FakeStream((b"a" * 10, b"b" * 10)), 15, sink, overflow)

    assert len(sink) == 15
    assert overflow.is_set()


def test_invoke_tool_uses_fixed_argv_no_shell_and_safe_cwd(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    def fake_popen(argv: list[str], **kwargs: object) -> FakeProcess:
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        return FakeProcess()

    monkeypatch.setattr(static_module.subprocess, "Popen", fake_popen)

    result = _invoke_tool(["ruff", "check", "-"], "print(1)\n", 5, 1024)

    assert result.ok is True
    assert result.stdout == b"[]"
    assert captured["argv"] == ["ruff", "check", "-"]
    kwargs = captured["kwargs"]
    assert isinstance(kwargs, dict)
    assert kwargs["shell"] is False
    assert kwargs["stdin"] == static_module.subprocess.PIPE
    assert "print(1)" not in " ".join(captured["argv"])  # type: ignore[arg-type]
    assert kwargs["env"]["PYTHONDONTWRITEBYTECODE"] == "1"
    assert kwargs["env"]["PYTHONNOUSERSITE"] == "1"
    assert kwargs["cwd"] != str(Path.cwd())


def test_static_service_marks_unavailable_tool_without_raising(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_invoke(
        argv: list[str],
        source: str,
        timeout_seconds: int,
        output_limit_bytes: int,
    ) -> ToolInvocationResult:
        if argv[0] == "ruff":
            return ToolInvocationResult(True, b"[]", b"", 0, False, False)
        return ToolInvocationResult(False, b"", b"", 1, False, False)

    monkeypatch.setattr(static_module, "_invoke_tool", fake_invoke)

    result = StaticAnalysisService(make_config()).run(make_bound_input())

    assert result.ruff_ok is True
    assert result.bandit_ok is False
    assert result.findings == []
    assert any(item.code == "bandit_unavailable" for item in result.issues)


def test_invoke_tool_handles_cleanup_timeout_safely(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        static_module.subprocess,
        "Popen",
        lambda *args, **kwargs: CleanupTimeoutProcess(),
    )

    result = _invoke_tool(["ruff", "check", "-"], "print(1)\n", 5, 1024)

    assert result.ok is False
    assert result.timed_out is True


def test_all_worker_runtime_errors_mark_both_analyzers_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_invoke(*args: Any, **kwargs: Any) -> ToolInvocationResult:
        raise RuntimeError("unexpected worker failure")

    monkeypatch.setattr(static_module, "_invoke_tool", fake_invoke)

    result = StaticAnalysisService(make_config()).run(make_bound_input())

    assert result.ruff_ok is False
    assert result.bandit_ok is False
    assert result.findings == []
    assert any(item.code == "ruff_unavailable" for item in result.issues)
    assert any(item.code == "bandit_unavailable" for item in result.issues)


def test_one_worker_runtime_error_preserves_partial_static(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_invoke(argv: list[str], *args: Any, **kwargs: Any) -> ToolInvocationResult:
        if argv[0] == "ruff":
            return ToolInvocationResult(True, b"[]", b"", 0, False, False)
        raise RuntimeError("unexpected bandit failure")

    monkeypatch.setattr(static_module, "_invoke_tool", fake_invoke)

    result = StaticAnalysisService(make_config()).run(make_bound_input())

    assert result.ruff_ok is True
    assert result.bandit_ok is False
    assert any(item.code == "bandit_unavailable" for item in result.issues)


class RecordingPersistence:
    def __init__(self) -> None:
        self.completed: list[Any] = []
        self.failed: list[Any] = []

    def persist_completed_result(
        self, result: Any, trigger_type: str, started_at: Any
    ) -> None:
        self.completed.append(result)

    def persist_failed_result(
        self, result: Any, trigger_type: str, started_at: Any
    ) -> None:
        self.failed.append(result)


def test_no_false_complete_when_static_workers_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_invoke(*args: Any, **kwargs: Any) -> ToolInvocationResult:
        raise RuntimeError("unexpected worker failure")

    monkeypatch.setattr(static_module, "_invoke_tool", fake_invoke)
    persistence = RecordingPersistence()
    service = CodeAnalysisService(
        config=make_config(),
        persistence=persistence,  # type: ignore[arg-type]
        static_service=StaticAnalysisService(make_config()),
        provider=NoopProvider(),
    )

    result = service.analyze(make_snapshot())  # type: ignore[arg-type]

    assert result.outcome == "failed"
    assert result.findings == []
    assert persistence.completed == []
    assert len(persistence.failed) == 1
    assert any(item.code == "static_analysis_unavailable" for item in result.issues)


def test_raw_finding_schema_rejects_unknown_source() -> None:
    with pytest.raises(ValidationError):
        RawFinding(
            source="unknown",  # type: ignore[arg-type]
            rule_id="X1",
            title="X1",
            description="test",
            file_path="pkg/a.py",
            line_number=1,
            severity="low",
            category="style",
            confidence="low",
        )


def test_total_timeout_contract_is_documented_as_best_effort() -> None:
    module_doc = (static_module.__doc__ or "").lower()
    run_doc = (static_module.StaticAnalysisService.run.__doc__ or "").lower()
    config_doc = (StaticToolConfig.__doc__ or "").lower()

    assert "best-effort" in module_doc
    assert "not a strict" in module_doc
    assert "best-effort" in run_doc
    assert "not a strict" in run_doc
    assert "best-effort" in config_doc


def test_static_service_uses_bounded_configured_concurrency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, int] = {}
    original_executor = static_module.ThreadPoolExecutor

    class RecordingExecutor(original_executor):  # type: ignore[misc, valid-type]
        def __init__(self, max_workers: int) -> None:
            captured["max_workers"] = max_workers
            super().__init__(max_workers=max_workers)

    monkeypatch.setattr(static_module, "ThreadPoolExecutor", RecordingExecutor)
    monkeypatch.setattr(
        static_module,
        "_invoke_tool",
        lambda *args, **kwargs: ToolInvocationResult(True, b"[]", b"", 0, False, False),
    )
    config = AnalysisConfig(
        limits=AnalysisLimits(),
        static=StaticToolConfig(max_concurrency=8),
        ai=AIProviderConfig(),
    )

    StaticAnalysisService(config).run(make_bound_input())

    assert captured["max_workers"] == 8
