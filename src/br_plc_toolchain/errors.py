"""Structured error types and exit-code mapping."""

from __future__ import annotations

from typing import Any

EXIT_CODES: dict[str, int] = {
    # 1: runtime errors
    "BUILD_FAILED": 1,
    "PVITRANSFER_FAILED": 1,
    "PVI_ERROR": 1,
    "VAR_NOT_FOUND": 1,
    "READ_FAILED": 1,
    "NOT_IMPLEMENTED": 1,
    "SIM_LOADER_EXITED": 1,
    # 2: usage, config, or environment errors
    "USAGE": 2,
    "PROJECT_NOT_FOUND": 2,
    "CONFIG_REQUIRED": 2,
    "TARGET_UNKNOWN": 2,
    "TOOLCHAIN_NOT_FOUND": 2,
    "RUC_NOT_FOUND": 2,
    "VALUE_INVALID": 2,
    "STRUCT_WRITE_UNSUPPORTED": 2,
    # 3: safety policy denial
    "POLICY_DENIED": 3,
    # 4: resource busy / conflict
    "BUILD_BUSY": 4,
    "SIM_IP_OCCUPIED": 4,
    # 5: timeout or unreachable target
    "PVI_UNREACHABLE": 5,
    "PVI_TIMEOUT": 5,
    "PVITRANSFER_TIMEOUT": 5,
    "SIM_START_TIMEOUT": 5,
    # 6: daemon failure
    "DAEMON_FAILED": 6,
}


def exit_code_for(code: str) -> int:
    return EXIT_CODES.get(code, 1)


class PlcError(Exception):
    """Structured CLI/runtime error with stable code and exit code."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        hint: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.data = data

    @property
    def exit_code(self) -> int:
        return exit_code_for(self.code)

    def to_dict(self) -> dict[str, Any]:
        err: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.hint:
            err["hint"] = self.hint
        return err
