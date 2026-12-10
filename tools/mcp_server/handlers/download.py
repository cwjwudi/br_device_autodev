"""MCP tool handlers for download."""

from __future__ import annotations

import time
import uuid
from typing import Any

import toolchain as tc


def _resolve_target_meta(project: dict[str, Any], target: str) -> tuple[str, dict[str, Any]]:
    targets = project.get("targets") if isinstance(project, dict) else None
    target_cfg = targets.get(target) if isinstance(targets, dict) and isinstance(targets.get(target), dict) else {}
    role = str(target_cfg.get("role") or ("arsim" if target == "arsim" else "")).strip().lower()
    return role, target_cfg


def _resolve_strict_download_check(
    arguments: dict[str, Any],
    *,
    target_role: str,
    target_cfg: dict[str, Any],
) -> bool | None:
    if "strict_download_check" in arguments and arguments["strict_download_check"] is not None:
        return bool(arguments["strict_download_check"])
    if isinstance(target_cfg.get("strict_download_check"), bool):
        return bool(target_cfg["strict_download_check"])
    if target_role in ("dedicated_test_plc", "test_plc"):
        return True
    return None


def _policy_denied_download(
    *,
    tool_name: str,
    command: str,
    target: str,
    target_role: str,
    reason: str,
) -> dict[str, Any]:
    data = {
        "command": command,
        "ok": False,
        "executed": False,
        "target": target,
        "target_role": target_role,
        "decision": "block",
        "error_code": "POLICY_DENIED",
        "error": reason,
        "reasons": [reason],
        "retryable": False,
    }
    return tc.wrap_result(tool_name, command, data, target)


def plc_check_download(arguments: dict[str, Any]) -> dict[str, Any]:
    options = tc.resolve_call_options(arguments, default_target="arsim")
    target = options["target"]
    project, _ = tc.load_project_config(options["project_path"], tc.REPO_ROOT)
    target_role, target_cfg = _resolve_target_meta(project, target)
    bypass = arguments.get("bypass_download_safety") is True
    force_arsim = arguments.get("force_arsim_download") is True

    if target_role == "production":
        return _policy_denied_download(
            tool_name="plc_check_download",
            command="CheckDownload",
            target=target,
            target_role=target_role,
            reason=f"Target '{target}' has role 'production'; downloads are permanently denied.",
        )
    if (bypass or force_arsim) and target_role and target_role != "arsim":
        return _policy_denied_download(
            tool_name="plc_check_download",
            command="CheckDownload",
            target=target,
            target_role=target_role,
            reason=f"bypass_download_safety/force_arsim_download is permanently denied for target role '{target_role}'.",
        )

    strict_check = _resolve_strict_download_check(
        arguments, target_role=target_role, target_cfg=target_cfg
    )
    data = tc.run_plc_toolchain(
        "CheckDownload",
        target=target,
        project_path=options["project_path"],
        config=options["config"],
        targets_path=options["targets_path"],
        toolchain=options["toolchain"],
        toolchains_path=options["toolchains_path"],
        package_path=arguments.get("package_path"),
        transfer_pil_path=arguments.get("transfer_pil_path"),
        force_arsim_download=force_arsim,
        bypass_download_safety=bypass,
        strict_download_check=strict_check,
        timeout_seconds=int(arguments.get("timeout_seconds") or 90),
    )
    return tc.wrap_result("plc_check_download", "CheckDownload", data, target)


def plc_download_ruc(arguments: dict[str, Any]) -> dict[str, Any]:
    from br_plc_toolchain.services.runtime_pvi import validate_target_name

    started = tc.download.RECEIVED_AT.get() or time.monotonic()
    options = tc.resolve_call_options(arguments, default_target="arsim", require_explicit_target=True)
    target = validate_target_name(options["target"])
    project, _ = tc.load_project_config(options["project_path"], tc.REPO_ROOT)
    target_role, target_cfg = _resolve_target_meta(project, target)
    bypass = arguments.get("bypass_download_safety") is True
    force_arsim = arguments.get("force_arsim_download") is True

    if target_role == "production":
        return _policy_denied_download(
            tool_name="plc_download_ruc",
            command="Download",
            target=target,
            target_role=target_role,
            reason=f"Target '{target}' has role 'production'; downloads are permanently denied.",
        )
    if (bypass or force_arsim) and target_role and target_role != "arsim":
        return _policy_denied_download(
            tool_name="plc_download_ruc",
            command="Download",
            target=target,
            target_role=target_role,
            reason=f"bypass_download_safety/force_arsim_download is permanently denied for target role '{target_role}'.",
        )

    timeout = tc.download.download_timeout(
        project,
        arguments.get("timeout_seconds"),
        target_role=target_role or "arsim",
    )
    strict_check = _resolve_strict_download_check(
        arguments, target_role=target_role, target_cfg=target_cfg
    )
    operation_id = tc._CURRENT_OPERATION_ID.get() or uuid.uuid4().hex
    tc.download_recovery.bind(operation_id, timeout, started + timeout)
    data = tc.run_plc_toolchain(
        "Download",
        target=target,
        project_path=options["project_path"],
        config=options["config"],
        targets_path=options["targets_path"],
        toolchain=options["toolchain"],
        toolchains_path=options["toolchains_path"],
        package_path=arguments.get("package_path"),
        transfer_pil_path=arguments.get("transfer_pil_path"),
        execute=arguments.get("execute") is True,
        force_arsim_download=force_arsim,
        bypass_download_safety=bypass,
        strict_download_check=strict_check,
        timeout_seconds=timeout,
        download_deadline=started + timeout,
        operation_id=operation_id,
    )
    data["effective_timeout_seconds"] = timeout
    return tc.wrap_result("plc_download_ruc", "Download", data, target)
