"""Deterministic CLI exit codes mapped from structured toolchain payloads."""

from __future__ import annotations

from typing import Any


EXIT_OK = 0
EXIT_ERROR = 1
EXIT_VALIDATION = 2
EXIT_POLICY = 3
EXIT_CONFLICT = 4
EXIT_TIMEOUT = 5
EXIT_DAEMON = 6

_DAEMON_CODES = {
    "DAEMON_START_FAILED",
    "DAEMON_UNAVAILABLE",
    "UNAUTHORIZED",
}

_TIMEOUT_CODES = {
    "TOOLCHAIN_TIMEOUT",
    "PVI_OPERATION_TIMEOUT",
    "PVI_CONNECTION_UNAVAILABLE",
    "PVI_WORKER_DIRTY",
    "ARSIM_START_TIMEOUT",
    "INSTALL_TIMEOUT",
}

_CONFLICT_CODES = {
    "LOCK_CONFLICT",
    "DOWNLOAD_TARGET_PROTECTED",
    "DOWNLOAD_SERVER_BUSY",
    "RATE_LIMITED",
    "TRACE_ALREADY_RUNNING",
    "DOWNLOAD_REQUEST_ID_CONFLICT",
    "ARSIM_IP_OCCUPIED",
}

_POLICY_CODES = {
    "POLICY_DENIED",
    "CONFIRMATION_REQUIRED",
    "TOOL_DISABLED",
    "PVI_SESSION_FINGERPRINT_MISMATCH",
    "SAFETY_CHECK_FAILED",
    "DOWNLOAD_SAFETY_DENIED",
}

_VALIDATION_CODES = {
    "CONFIGURATION_ERROR",
    "INVALID_TARGET_NAME",
    "CLI_USAGE_ERROR",
    "TRACE_DURATION_INVALID",
    "TRACE_INTERVAL_INVALID",
    "TRACE_VARIABLES_REQUIRED",
    "TRACE_VARIABLE_LIMIT",
    "AUDIT_NOT_FOUND",
    "LOG_NOT_FOUND",
}


def _extract_error_code(payload: dict[str, Any]) -> str:
    code = payload.get("error_code")
    if isinstance(code, str) and code:
        return code
    data = payload.get("data")
    if isinstance(data, dict):
        nested = data.get("error_code")
        if isinstance(nested, str) and nested:
            return nested
    return ""


def exit_code_for_payload(payload: dict[str, Any]) -> int:
    if payload.get("ok") is True:
        return EXIT_OK

    code = _extract_error_code(payload)
    stage = str(payload.get("stage") or "").lower()
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}

    if code in _DAEMON_CODES:
        return EXIT_DAEMON
    if code in _TIMEOUT_CODES:
        return EXIT_TIMEOUT
    if code in _CONFLICT_CODES:
        return EXIT_CONFLICT
    if code in _POLICY_CODES or stage == "policy":
        return EXIT_POLICY
    if data.get("decision") == "deny":
        return EXIT_POLICY
    if code in _VALIDATION_CODES or stage == "validation" or payload.get("validation_errors"):
        return EXIT_VALIDATION

    error_text = str(payload.get("error") or "")
    if (
        "POLICY_DENIED" in error_text
        or "CONFIRMATION_REQUIRED" in error_text
        or "requires execute=true" in error_text.lower()
        or "permanently denied" in error_text.lower()
        or "blacklisted" in error_text.lower()
        or "not in write whitelist" in error_text.lower()
    ):
        return EXIT_POLICY

    return EXIT_ERROR
