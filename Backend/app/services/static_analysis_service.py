"""Bounded subprocess adapters for Ruff and Bandit static analysis.

Repository source is never executed. Source text is passed only through stdin,
arguments are fixed by application configuration, and repository tool config
is never discovered. All stdout/stderr reads are byte-bounded.

The configured ``total_timeout_seconds`` value is a best-effort analysis
budget. Work is coordinated by a thread pool, so a task that does not terminate
promptly can outlive the nominal deadline; this is not a strict end-to-end
wall-clock guarantee. Per-tool timeouts and deterministic cleanup remain the
primary subprocess protections.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any

from app.core.analysis_config import (
    AIProviderConfig,
    AnalysisConfig,
    AnalysisLimits,
    StaticToolConfig,
)
from app.core.exceptions import AppException
from app.core.logging import get_logger
from app.schemas.analysis import (
    AnalysisCategory,
    AnalysisIssue,
    AnalysisSeverity,
    BoundedAnalysisInput,
    Confidence,
    RawFinding,
)
from app.services.finding_pipeline import evidence_digest, issue, redact_text

logger = get_logger(__name__)

_RUFF_ALLOWED_EXIT_CODES = frozenset({0, 1})
_BANDIT_ALLOWED_EXIT_CODES = frozenset({0, 1})
_READ_CHUNK_BYTES = 4096


class StaticAnalysisError(AppException):
    """Safe exception for static analyzer configuration or execution failure."""

    status_code = 500
    code = "static_analysis_unavailable"
    message = "Static analysis is temporarily unavailable."


@dataclass(frozen=True)
class ToolInvocationResult:
    ok: bool
    stdout: bytes
    stderr: bytes
    returncode: int | None
    timed_out: bool
    overflow: bool


@dataclass(frozen=True)
class StaticAnalysisResult:
    ruff_ok: bool
    bandit_ok: bool
    findings: list[RawFinding]
    issues: list[AnalysisIssue]


def _bounded_reader(
    stream: Any,
    limit: int,
    sink: bytearray,
    overflow_event: threading.Event,
) -> None:
    total = 0
    while True:
        chunk = stream.read(_READ_CHUNK_BYTES)
        if not chunk:
            break

        remaining = limit - total
        if remaining > 0:
            sink.extend(chunk[:remaining])

        total += len(chunk)
        if total > limit:
            overflow_event.set()
            break


def _write_stdin(stream: Any, payload: bytes) -> None:
    try:
        stream.write(payload)
        stream.flush()
    except (BrokenPipeError, OSError):
        pass
    finally:
        try:
            stream.close()
        except OSError:
            pass


def _invoke_tool(
    argv: list[str],
    source: str,
    timeout_seconds: int,
    output_limit_bytes: int,
) -> ToolInvocationResult:
    """Run one fixed-argv tool with stdin source and bounded output."""

    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONNOUSERSITE"] = "1"

    stdout = bytearray()
    stderr = bytearray()
    overflow_event = threading.Event()

    with tempfile.TemporaryDirectory(prefix="codevanta-analysis-") as safe_cwd:
        process = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=safe_cwd,
            env=env,
            shell=False,
        )

        writer = threading.Thread(
            target=_write_stdin,
            args=(process.stdin, source.encode("utf-8")),
            daemon=True,
        )
        stdout_reader = threading.Thread(
            target=_bounded_reader,
            args=(process.stdout, output_limit_bytes, stdout, overflow_event),
            daemon=True,
        )
        stderr_reader = threading.Thread(
            target=_bounded_reader,
            args=(process.stderr, output_limit_bytes, stderr, overflow_event),
            daemon=True,
        )

        writer.start()
        stdout_reader.start()
        stderr_reader.start()

        deadline = time.monotonic() + timeout_seconds
        timed_out = False

        while process.poll() is None:
            if overflow_event.is_set():
                try:
                    process.kill()
                except OSError:
                    pass
                break

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                try:
                    process.kill()
                except OSError:
                    pass
                break

            try:
                process.wait(timeout=min(0.1, remaining))
            except subprocess.TimeoutExpired:
                continue

        try:
            process.wait(timeout=5)
        except (subprocess.TimeoutExpired, OSError):
            timed_out = True
            try:
                process.kill()
            except OSError:
                pass
            try:
                process.wait(timeout=5)
            except (subprocess.TimeoutExpired, OSError):
                pass

        writer.join(timeout=2)
        stdout_reader.join(timeout=2)
        stderr_reader.join(timeout=2)

    overflow = overflow_event.is_set()
    ok = (
        not timed_out
        and not overflow
        and process.returncode is not None
        and process.returncode in _RUFF_ALLOWED_EXIT_CODES | _BANDIT_ALLOWED_EXIT_CODES
    )

    return ToolInvocationResult(
        ok=ok,
        stdout=bytes(stdout),
        stderr=bytes(stderr),
        returncode=process.returncode,
        timed_out=timed_out,
        overflow=overflow,
    )


def _source_lines(source: str) -> list[str]:
    return source.splitlines()


def _excerpt(source: str, line_number: int | None, limit: int) -> str:
    if line_number is None:
        return ""

    lines = _source_lines(source)
    if not 1 <= line_number <= len(lines):
        return ""

    return redact_text(lines[line_number - 1], limit)


def _ruff_severity_and_category(
    code: str,
) -> tuple[AnalysisSeverity, AnalysisCategory]:
    if code.startswith("S"):
        return "high", "security"
    if code.startswith("B"):
        return "medium", "best_practice"
    if code.startswith(("F", "E9")):
        return "medium", "correctness"
    return "low", "style"


def normalize_ruff_json(
    payload: Any,
    file_path: str,
    source: str,
    limits: AnalysisLimits,
) -> tuple[list[RawFinding], list[AnalysisIssue]]:
    """Convert validated Ruff JSON entries into normalized raw findings."""

    if not isinstance(payload, list):
        raise StaticAnalysisError(message="Ruff returned an invalid JSON structure.")

    findings: list[RawFinding] = []
    output_issues: list[AnalysisIssue] = []

    for entry in payload:
        if not isinstance(entry, dict):
            output_issues.append(
                issue("finding_validation_rejected", "A tool entry was rejected.")
            )
            continue

        code = entry.get("code")
        message = entry.get("message")
        location = entry.get("location")

        if (
            not isinstance(code, str)
            or not isinstance(message, str)
            or not isinstance(location, dict)
        ):
            output_issues.append(
                issue("finding_validation_rejected", "A tool entry was rejected.")
            )
            continue

        line_number = location.get("row")
        if (
            not isinstance(line_number, int)
            or isinstance(line_number, bool)
            or line_number < 1
        ):
            output_issues.append(
                issue("finding_validation_rejected", "A tool entry was rejected.")
            )
            continue

        severity, category = _ruff_severity_and_category(code.upper())
        excerpt = _excerpt(source, line_number, limits.evidence_excerpt_chars)

        try:
            findings.append(
                RawFinding(
                    source="ruff",
                    rule_id=code,
                    title=code,
                    description=message[: limits.max_description_chars],
                    file_path=file_path,
                    line_number=line_number,
                    severity=severity,
                    category=category,
                    confidence="medium",
                    evidence_excerpt_redacted=excerpt,
                    evidence_digest=evidence_digest(excerpt),
                )
            )
        except ValueError:
            output_issues.append(
                issue("finding_validation_rejected", "A tool entry was rejected.")
            )

    return findings, output_issues


_BANDIT_SEVERITY: dict[str, AnalysisSeverity] = {
    "HIGH": "high",
    "MEDIUM": "medium",
    "LOW": "low",
}

_BANDIT_CONFIDENCE: dict[str, Confidence] = {
    "HIGH": "high",
    "MEDIUM": "medium",
    "LOW": "low",
}


def normalize_bandit_json(
    payload: Any,
    file_path: str,
    source: str,
    limits: AnalysisLimits,
) -> tuple[list[RawFinding], list[AnalysisIssue]]:
    """Convert validated Bandit JSON results into normalized raw findings."""

    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise StaticAnalysisError(message="Bandit returned an invalid JSON structure.")

    if payload.get("errors"):
        raise StaticAnalysisError(message="Bandit reported analysis errors.")

    findings: list[RawFinding] = []
    output_issues: list[AnalysisIssue] = []

    for entry in payload["results"]:
        if not isinstance(entry, dict):
            output_issues.append(
                issue("finding_validation_rejected", "A tool entry was rejected.")
            )
            continue

        rule_id = entry.get("test_id")
        message = entry.get("issue_text")
        line_number = entry.get("line_number")
        raw_severity = entry.get("issue_severity")
        raw_confidence = entry.get("issue_confidence")

        if (
            not isinstance(rule_id, str)
            or not isinstance(message, str)
            or not isinstance(line_number, int)
            or isinstance(line_number, bool)
            or line_number < 1
            or not isinstance(raw_severity, str)
            or not isinstance(raw_confidence, str)
        ):
            output_issues.append(
                issue("finding_validation_rejected", "A tool entry was rejected.")
            )
            continue

        severity = _BANDIT_SEVERITY.get(raw_severity.upper())
        confidence = _BANDIT_CONFIDENCE.get(raw_confidence.upper())

        if severity is None or confidence is None:
            output_issues.append(
                issue("finding_validation_rejected", "A tool entry was rejected.")
            )
            continue

        snippet = entry.get("code")
        excerpt = (
            redact_text(snippet, limits.evidence_excerpt_chars)
            if isinstance(snippet, str)
            else ""
        )

        if not excerpt:
            excerpt = _excerpt(source, line_number, limits.evidence_excerpt_chars)

        try:
            findings.append(
                RawFinding(
                    source="bandit",
                    rule_id=rule_id,
                    title=rule_id,
                    description=message[: limits.max_description_chars],
                    file_path=file_path,
                    line_number=line_number,
                    severity=severity,
                    category="security",
                    confidence=confidence,
                    evidence_excerpt_redacted=excerpt,
                    evidence_digest=evidence_digest(excerpt),
                )
            )
        except ValueError:
            output_issues.append(
                issue("finding_validation_rejected", "A tool entry was rejected.")
            )

    return findings, output_issues


def _parse_json(result: ToolInvocationResult) -> Any:
    if not result.ok:
        raise StaticAnalysisError(message="A static analyzer execution failed.")

    try:
        return json.loads(result.stdout.decode("utf-8", errors="replace"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise StaticAnalysisError(
            message="A static analyzer returned invalid output."
        ) from exc


def _ruff_argv(config: StaticToolConfig, file_path: str) -> list[str]:
    return [
        config.ruff_executable,
        "check",
        "--isolated",
        "--no-cache",
        "--output-format",
        "json",
        "--target-version",
        config.ruff_target_version,
        "--select",
        config.ruff_select,
        "--stdin-filename",
        file_path,
        "-",
    ]


def _bandit_argv(config: StaticToolConfig) -> list[str]:
    return [
        config.bandit_executable,
        "-q",
        "-f",
        "json",
        "--severity-level",
        "all",
        "--confidence-level",
        "all",
        "-",
    ]


def _append_issue_once(
    issues: list[AnalysisIssue],
    candidate: AnalysisIssue,
) -> None:
    if all(existing.code != candidate.code for existing in issues):
        issues.append(candidate)


class StaticAnalysisService:
    """Run Ruff and Bandit over parsed source files with hard resource bounds."""

    def __init__(self, config: AnalysisConfig | None = None) -> None:
        self.config = config or AnalysisConfig(
            limits=AnalysisLimits(),
            static=StaticToolConfig(),
            ai=AIProviderConfig(),
        )

    def run(self, input_data: BoundedAnalysisInput) -> StaticAnalysisResult:
        """Analyze parsed files under a best-effort total time budget.

        ``total_timeout_seconds`` is not a strict end-to-end wall-clock limit:
        thread-pool tasks that do not terminate promptly can exceed it.
        """

        eligible = [
            file
            for file in input_data.files
            if file.understanding.parse_status == "parsed"
        ]

        if not eligible:
            return StaticAnalysisResult(
                ruff_ok=True,
                bandit_ok=True,
                findings=[],
                issues=[],
            )

        findings: list[RawFinding] = []
        issues: list[AnalysisIssue] = []
        outcomes: dict[str, bool] = {"ruff": True, "bandit": True}
        deadline = time.monotonic() + self.config.static.total_timeout_seconds
        lock = threading.Lock()

        def run_one(tool: str, bound_file: Any) -> None:
            try:
                remaining = max(0, int(deadline - time.monotonic()))

                if remaining <= 0:
                    with lock:
                        outcomes[tool] = False
                        _append_issue_once(
                            issues,
                            issue(
                                f"{tool}_unavailable",  # type: ignore[arg-type]
                                "A static analyzer exceeded the total analysis budget.",
                                source=tool,  # type: ignore[arg-type]
                            ),
                        )
                    return

                if tool == "ruff":
                    argv = _ruff_argv(
                        self.config.static,
                        bound_file.file_path,
                    )
                else:
                    argv = _bandit_argv(self.config.static)

                try:
                    result = _invoke_tool(
                        argv,
                        bound_file.source_content,
                        min(
                            remaining,
                            self.config.static.tool_timeout_seconds,
                        ),
                        self.config.static.output_limit_bytes,
                    )

                    payload = _parse_json(result)

                    if tool == "ruff":
                        tool_findings, tool_issues = normalize_ruff_json(
                            payload,
                            bound_file.file_path,
                            bound_file.source_content,
                            self.config.limits,
                        )
                    else:
                        tool_findings, tool_issues = normalize_bandit_json(
                            payload,
                            bound_file.file_path,
                            bound_file.source_content,
                            self.config.limits,
                        )

                    with lock:
                        findings.extend(tool_findings)
                        for item in tool_issues:
                            _append_issue_once(issues, item)

                except (StaticAnalysisError, OSError):
                    with lock:
                        outcomes[tool] = False
                        _append_issue_once(
                            issues,
                            issue(
                                f"{tool}_unavailable",  # type: ignore[arg-type]
                                "A static analyzer did not complete successfully.",
                                source=tool,  # type: ignore[arg-type]
                            ),
                        )

            # This is the worker's final safety boundary. Unexpected errors
            # must not escape the worker or expose internal exception details.
            except Exception:  # noqa: BLE001
                with lock:
                    outcomes[tool] = False
                    _append_issue_once(
                        issues,
                        issue(
                            f"{tool}_unavailable",  # type: ignore[arg-type]
                            "A static analyzer worker failed safely.",
                            source=tool,  # type: ignore[arg-type]
                        ),
                    )

                logger.warning("static analysis worker failed safely")

        tasks = [
            (tool, bound_file) for bound_file in eligible for tool in ("ruff", "bandit")
        ]

        future_tools: dict[Future[None], str] = {}

        with ThreadPoolExecutor(
            max_workers=self.config.static.max_concurrency
        ) as executor:
            for tool, bound_file in tasks:
                future_tools[executor.submit(run_one, tool, bound_file)] = tool

            for future in as_completed(future_tools):
                tool = future_tools[future]

                try:
                    future.result()

                # Defensive boundary for failures raised outside run_one's
                # own handler, including unexpected future-level failures.
                except Exception:  # noqa: BLE001
                    with lock:
                        outcomes[tool] = False
                        _append_issue_once(
                            issues,
                            issue(
                                f"{tool}_unavailable",  # type: ignore[arg-type]
                                "A static analyzer worker failed safely.",
                                source=tool,  # type: ignore[arg-type]
                            ),
                        )

                    logger.warning("static analysis worker failed safely")

        findings.sort(
            key=lambda item: (
                item.file_path,
                item.line_number or 0,
                item.rule_id,
                item.source,
            )
        )

        if len(findings) > self.config.limits.max_raw_findings:
            findings = findings[: self.config.limits.max_raw_findings]
            _append_issue_once(
                issues,
                issue(
                    "finding_limit_exceeded",
                    "Raw tool output was limited by policy.",
                ),
            )

        return StaticAnalysisResult(
            ruff_ok=outcomes["ruff"],
            bandit_ok=outcomes["bandit"],
            findings=findings,
            issues=issues,
        )


__all__ = [
    "StaticAnalysisError",
    "StaticAnalysisResult",
    "StaticAnalysisService",
    "ToolInvocationResult",
    "normalize_bandit_json",
    "normalize_ruff_json",
]
