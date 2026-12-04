"""Typed application errors that map onto HTTP responses with a remediation hint."""

from __future__ import annotations

from typing import Any


class LdsError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int = 400,
        hint: str | None = None,
        details: Any = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.hint = hint
        self.details = details

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.hint:
            out["hint"] = self.hint
        if self.details is not None:
            out["details"] = self.details
        return out


class NotFound(LdsError):
    def __init__(self, what: str, ident: str) -> None:
        super().__init__("not_found", f"{what} {ident} not found", status=404)


class Conflict(LdsError):
    def __init__(self, message: str, *, hint: str | None = None) -> None:
        super().__init__("conflict", message, status=409, hint=hint)
