"""MCP tool handlers for diagnostics."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import toolchain as tc


def plc_read_logger(arguments: dict[str, Any]) -> dict[str, Any]:
    from br_plc_toolchain.config import resolve_toolchain

    options = tc.resolve_call_options(arguments, default_target="arsim")
    target = options["target"]
    logger_type = str(arguments.get("logger_type") or "System")
    logger_name = str(arguments.get("logger_name") or "$arlogsys")
    logger_format = arguments.get("format")
    if logger_format is not None:
        logger_format = str(logger_format)
    output_path = arguments.get("output_path")
    if output_path is not None and not isinstance(output_path, str):
        raise ValueError("output_path must be a string.")
    severity = arguments.get("severity")
    if severity is not None:
        severity = str(severity)
    order = str(arguments.get("order") or "newest")
    summary_limit = int(arguments.get("limit") or 20)
    keep_temp_files = arguments.get("keep_temp_files") is True

    chain = resolve_toolchain(
        options["toolchain"] or None,
        registry_path=options["toolchains_path"] or None,
    )

    config: dict[str, Any] | None = None
    targets_file: Path | None = None
    target_ip = str(arguments.get("ip")).strip() if arguments.get("ip") else None
    target_role: str | None = None
    require_config_opt_in = True

    if options["targets_path"]:
        candidate = Path(options["targets_path"])
        if not candidate.is_absolute():
            candidate = tc.REPO_ROOT / candidate
        targets_file = candidate.resolve()
        config = json.loads(targets_file.read_text(encoding="utf-8-sig"))
    elif tc._RUNTIME_SERVICE is not None:
        try:
            runtime_target, runtime_config = tc._RUNTIME_SERVICE._resolve(target)
            target_ip = target_ip or runtime_target.ip
            target_role = runtime_target.role
            if isinstance(runtime_config, dict) and (
                "logger" in runtime_config or "allow_logger" in runtime_config
            ):
                config = runtime_config
            else:
                require_config_opt_in = False
        except (AttributeError, KeyError):
            require_config_opt_in = not bool(target_ip)
    else:
        require_config_opt_in = not bool(target_ip)

    logger_mod = tc._load_plc_logger_module()
    mode = str(arguments.get("mode") or "single").strip().lower()
    if mode == "aggregate":
        modules = arguments.get("modules")
        min_severity = str(arguments.get("min_severity") or "warning")
        since_minutes = arguments.get("since_minutes")
        max_entries = int(arguments.get("max_entries") or 50)
        data = logger_mod.diagnose_loggers(
            target=target,
            pvi_transfer_path=chain.pvi_transfer_exe,
            modules=modules,
            min_severity=min_severity,
            since_minutes=float(since_minutes) if since_minutes is not None else None,
            max_entries=max_entries,
            output_path=output_path,
            config=config,
            targets_file=targets_file,
            target_ip=target_ip,
            target_role=target_role,
            require_config_opt_in=require_config_opt_in,
            timeout_seconds=int(arguments.get("timeout_seconds") or 120),
            keep_temp_files=keep_temp_files,
            repo_root=tc.REPO_ROOT,
        )
        return tc.wrap_result("plc_read_logger", "ReadLoggerAggregate", data, target)
    data = logger_mod.read_logger(
        target=target,
        logger_type=logger_type,
        logger_name=logger_name,
        fmt=logger_format,
        output_path=output_path,
        pvi_transfer_path=chain.pvi_transfer_exe,
        config=config,
        targets_file=targets_file,
        target_ip=target_ip,
        target_role=target_role,
        require_config_opt_in=require_config_opt_in,
        timeout_seconds=int(arguments.get("timeout_seconds") or 120),
        summary_limit=summary_limit,
        severity=severity,
        order=order,
        keep_temp_files=keep_temp_files,
        repo_root=tc.REPO_ROOT,
    )
    return tc.wrap_result("plc_read_logger", "ReadLogger", data, target)


def diagnostic_options(arguments: dict[str, Any]) -> dict[str, str]:
    options = tc.resolve_call_options(arguments, default_target="arsim")
    options["environment"] = str(arguments.get("environment") or "")
    return options


def plc_doctor(arguments: dict[str, Any]) -> dict[str, Any]:
    options = diagnostic_options(arguments)
    data = tc.run_doctor(options)
    return tc.wrap_result("plc_doctor", "Doctor", data, options["target"])


def plc_validate_environment(arguments: dict[str, Any]) -> dict[str, Any]:
    options = diagnostic_options(arguments)
    data = tc.validate_environment(options)
    return tc.wrap_result(
        "plc_validate_environment", "ValidateEnvironment", data, options["target"]
    )


def plc_list_reports(arguments: dict[str, Any]) -> dict[str, Any]:
    data = tc.diagnostic_list_reports(
        limit=int(arguments.get("limit") or 20),
        kind=str(arguments.get("kind") or "all"),
        status=str(arguments.get("status") or "all"),
    )
    return tc.wrap_result("plc_list_reports", "ListReports", data, "")


def plc_read_report_summary(arguments: dict[str, Any]) -> dict[str, Any]:
    report_path = str(arguments.get("report_path") or "").strip()
    if not report_path:
        raise ValueError("report_path is required.")
    data = tc.diagnostic_read_report_summary(report_path)
    return tc.wrap_result("plc_read_report_summary", "ReadReportSummary", data, "")


def plc_verify_opcua(arguments: dict[str, Any]) -> dict[str, Any]:
    options = tc.resolve_call_options(arguments, default_target="arsim")
    target = options["target"]
    opcua_node_ids = arguments.get("opcua_node_ids")
    if opcua_node_ids is not None and not isinstance(opcua_node_ids, list):
        raise ValueError("opcua_node_ids must be an array of strings.")
    data = tc.run_plc_toolchain(
        "VerifyOpcUa",
        target=target,
        project_path=options["project_path"],
        config=options["config"],
        targets_path=options["targets_path"],
        toolchain=options["toolchain"],
        toolchains_path=options["toolchains_path"],
        opcua_node_ids=[str(item) for item in opcua_node_ids] if opcua_node_ids else None,
        timeout_seconds=int(arguments.get("timeout_seconds") or 60),
    )
    return tc.wrap_result("plc_verify_opcua", "VerifyOpcUa", data, target)


def plc_run_arsim_closed_loop(arguments: dict[str, Any]) -> dict[str, Any]:
    options = tc.resolve_call_options(
        arguments, default_target="arsim", require_explicit_target=True
    )
    target = options["target"]
    execute = arguments.get("execute") is True
    data = tc.run_plc_toolchain(
        "RunArsimClosedLoop",
        target=target,
        project_path=options["project_path"],
        config=options["config"],
        targets_path=options["targets_path"],
        toolchain=options["toolchain"],
        toolchains_path=options["toolchains_path"],
        execute=execute,
        force_arsim_download=arguments.get("force_arsim_download") is True,
        bypass_download_safety=arguments.get("bypass_download_safety") is True,
        timeout_seconds=int(arguments.get("timeout_seconds") or 600),
    )
    return tc.wrap_result("plc_run_arsim_closed_loop", "RunArsimClosedLoop", data, target)


def plc_run_verification_suite(arguments: dict[str, Any]) -> dict[str, Any]:
    options = tc.resolve_call_options(arguments, default_target="arsim")
    target = options["target"]
    data = tc.run_plc_toolchain(
        "RunVerificationSuite",
        target=target,
        project_path=options["project_path"],
        config=options["config"],
        targets_path=options["targets_path"],
        toolchain=options["toolchain"],
        toolchains_path=options["toolchains_path"],
        timeout_seconds=int(arguments.get("timeout_seconds") or 120),
    )
    return tc.wrap_result("plc_run_verification_suite", "RunVerificationSuite", data, target)


def plc_run_io_test_case(arguments: dict[str, Any]) -> dict[str, Any]:
    options = tc.resolve_call_options(
        arguments, default_target="arsim", require_explicit_target=True
    )
    target = options["target"]
    case_name = arguments.get("case_name")
    if not case_name:
        raise ValueError("case_name is required.")
    execute = arguments.get("execute") is True
    data = tc.run_plc_toolchain(
        "RunIoTestCase",
        target=target,
        project_path=options["project_path"],
        config=options["config"],
        targets_path=options["targets_path"],
        toolchain=options["toolchain"],
        toolchains_path=options["toolchains_path"],
        suite_path=str(arguments.get("suite_path") or "tests\\plc\\lqr_io_tests.json"),
        case_name=str(case_name),
        execute=execute,
        settle_ms=int(arguments.get("settle_ms") or 100),
        timeout_seconds=int(arguments.get("timeout_seconds") or 180),
    )
    return tc.wrap_result("plc_run_io_test_case", "RunIoTestCase", data, target)


def plc_run_test_suite(arguments: dict[str, Any]) -> dict[str, Any]:
    options = tc.resolve_call_options(
        arguments, default_target="arsim", require_explicit_target=True
    )
    target = options["target"]
    execute = arguments.get("execute") is True
    data = tc.run_plc_toolchain(
        "RunTestSuite",
        target=target,
        project_path=options["project_path"],
        config=options["config"],
        targets_path=options["targets_path"],
        toolchain=options["toolchain"],
        toolchains_path=options["toolchains_path"],
        suite_path=str(arguments.get("suite_path") or "tests\\plc\\lqr_io_tests.json"),
        execute=execute,
        settle_ms=int(arguments.get("settle_ms") or 100),
        timeout_seconds=int(arguments.get("timeout_seconds") or 600),
    )
    return tc.wrap_result("plc_run_test_suite", "RunTestSuite", data, target)


def plc_reset_test_harness(arguments: dict[str, Any]) -> dict[str, Any]:
    options = tc.resolve_call_options(
        arguments, default_target="arsim", require_explicit_target=True
    )
    target = options["target"]
    execute = arguments.get("execute") is True
    data = tc.run_plc_toolchain(
        "ResetTestHarness",
        target=target,
        project_path=options["project_path"],
        config=options["config"],
        targets_path=options["targets_path"],
        toolchain=options["toolchain"],
        toolchains_path=options["toolchains_path"],
        suite_path=str(arguments.get("suite_path") or "tests\\plc\\lqr_io_tests.json"),
        execute=execute,
        timeout_seconds=int(arguments.get("timeout_seconds") or 120),
    )
    return tc.wrap_result("plc_reset_test_harness", "ResetTestHarness", data, target)
