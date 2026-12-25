"""Defensive payload-validation boundary for the ``analysis_run`` handler.

This module reuses the existing ``app.schemas.job.AnalysisRunPayload`` model as
the single payload contract and converts invalid inputs into the documented safe
terminal ``analysis_invalid_payload`` failure. It does not perform ownership or
installation validation, snapshot retrieval, analysis execution, persistence,
or any job lifecycle writes.
"""

from __future__ import annotations

from collections.abc import Mapping

from pydantic import ValidationError

from app.schemas.job import AnalysisRunPayload
from app.worker.contracts import JobExecutionResult, JobFailureClass, JobOutcome
from app.worker.errors import TerminalJobError

ANALYSIS_INVALID_PAYLOAD_CODE = "analysis_invalid_payload"
ANALYSIS_INVALID_PAYLOAD_MESSAGE = "Analysis run failed."


def analysis_invalid_payload_error() -> TerminalJobError:
    """Return the safe terminal error for an invalid analysis payload."""

    return TerminalJobError(
        ANALYSIS_INVALID_PAYLOAD_MESSAGE,
        code=ANALYSIS_INVALID_PAYLOAD_CODE,
    )


def analysis_invalid_payload_result() -> JobExecutionResult:
    """Return the safe terminal worker result for an invalid analysis payload."""

    return JobExecutionResult(
        outcome=JobOutcome.FAILED,
        failure_class=JobFailureClass.TERMINAL,
        error_code=ANALYSIS_INVALID_PAYLOAD_CODE,
        error_message=ANALYSIS_INVALID_PAYLOAD_MESSAGE,
    )


def validate_analysis_run_payload(payload: object) -> AnalysisRunPayload:
    """Validate a handler-context payload with ``AnalysisRunPayload``.

    Accepts the runtime's frozen ``Mapping`` representation without mutating it.
    Invalid input raises a safe ``TerminalJobError`` with the documented
    ``analysis_invalid_payload`` code and generic message; Pydantic details and
    payload values never appear in the raised error or its traceback chain.
    """

    candidate = dict(payload) if isinstance(payload, Mapping) else payload
    try:
        return AnalysisRunPayload.model_validate(candidate)
    except ValidationError:
        raise analysis_invalid_payload_error() from None


__all__ = [
    "ANALYSIS_INVALID_PAYLOAD_CODE",
    "ANALYSIS_INVALID_PAYLOAD_MESSAGE",
    "analysis_invalid_payload_error",
    "analysis_invalid_payload_result",
    "validate_analysis_run_payload",
]
