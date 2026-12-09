from typing import Any, Generic, TypeVar

from pydantic import BaseModel

T = TypeVar("T")


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: list[dict[str, Any]] | None = None


class APIResponse(BaseModel, Generic[T]):
    success: bool
    message: str
    data: T | None = None
    error: ErrorDetail | None = None

    @classmethod
    def ok(
        cls,
        data: T | None = None,
        message: str = "Success",
    ) -> "APIResponse[T]":
        return cls(
            success=True,
            message=message,
            data=data,
            error=None,
        )

    @classmethod
    def fail(
        cls,
        code: str,
        message: str,
        details: list[dict[str, Any]] | None = None,
        top_message: str | None = None,
    ) -> "APIResponse[None]":
        return cls(
            success=False,
            message=top_message or message,
            data=None,
            error=ErrorDetail(
                code=code,
                message=message,
                details=details,
            ),
        )
