from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from contextvars import ContextVar
from pathlib import Path
from typing import Any
from project_config import load_project_config

import download
import download_recovery

from diagnostics import (
    list_reports as diagnostic_list_reports,
    read_report_summary as diagnostic_read_report_summary,
    run_doctor,
    validate_environment,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))
PLC_TOOLCHAIN = REPO_ROOT / "tools" / "plc_toolchain.ps1"
AS_LIBRARY_MANAGER = REPO_ROOT / "tools" / "as_library_manager.py"
GENERATED_DIR = REPO_ROOT / "var"
DEFAULT_PROJECT_PATH = ""
DEFAULT_CONFIG = ""
DEFAULT_TARGETS_PATH = ""
DEFAULT_TOOLCHAINS_PATH = "config\\toolchains\\toolchains.json"

_RUNTIME_SERVICE = None
_RUNTIME_SERVICE_LOCK = threading.Lock()
_TRACE_MANAGER = None
_CATALOG_WATCHER = None
_ACTIVE_PROCESSES: dict[str, int] = {}
_CANCELLED_OPERATIONS: set[str] = set()
_PROCESS_LOCK = threading.RLock()
_CURRENT_OPERATION_ID: ContextVar[str | None] = ContextVar("br_plc_operation_id", default=None)
_SCOPED_RUNTIME: ContextVar[tuple[Any, Any] | None] = ContextVar("br_plc_scoped_runtime", default=None)


def set_scoped_runtime(service: Any, trace_manager: Any):
    return _SCOPED_RUNTIME.set((service, trace_manager))


def reset_scoped_runtime(token: object) -> None:
    _SCOPED_RUNTIME.reset(token)  # type: ignore[arg-type]


def current_runtime_service_if_any():
    scoped = _SCOPED_RUNTIME.get()
    if scoped is not None:
        return scoped[0]
    return _RUNTIME_SERVICE


def start_catalog_watcher() -> None:
    global _CATALOG_WATCHER
    from catalog_watch import CatalogWatcher
    _CATALOG_WATCHER = CatalogWatcher()


def close_catalog_watcher() -> None:
    global _CATALOG_WATCHER
    watcher, _CATALOG_WATCHER = _CATALOG_WATCHER, None
    if watcher is not None:
        watcher.close()


def runtime_pvi_service():
    scoped = _SCOPED_RUNTIME.get()
    if scoped is not None:
        return scoped[0]
    global _RUNTIME_SERVICE
    if _RUNTIME_SERVICE is None:
        with _RUNTIME_SERVICE_LOCK:
            if _RUNTIME_SERVICE is None:
                from br_plc_toolchain.services import RuntimePviService

                _RUNTIME_SERVICE = RuntimePviService()
    return _RUNTIME_SERVICE


def close_runtime_pvi_service() -> None:
    global _RUNTIME_SERVICE, _TRACE_MANAGER
    with _RUNTIME_SERVICE_LOCK:
        service = _RUNTIME_SERVICE
        trace_manager = _TRACE_MANAGER
        _RUNTIME_SERVICE = None
        _TRACE_MANAGER = None
    if trace_manager is not None:
        trace_manager.close()
    if service is not None:
        service.close()


def pvi_trace_manager():
    scoped = _SCOPED_RUNTIME.get()
    if scoped is not None:
        return scoped[1]
    global _TRACE_MANAGER
    if _TRACE_MANAGER is None:
        service = runtime_pvi_service()
        with _RUNTIME_SERVICE_LOCK:
            if _TRACE_MANAGER is None:
                from br_plc_toolchain.services.pvi_trace import TraceManager

                _TRACE_MANAGER = TraceManager(service)
    return _TRACE_MANAGER


def set_operation_id(operation_id: str):
    return _CURRENT_OPERATION_ID.set(operation_id)


def reset_operation_id(token: object) -> None:
    _CURRENT_OPERATION_ID.reset(token)  # type: ignore[arg-type]


def cancel_operation(operation_id: str) -> dict[str, Any]:
    with _PROCESS_LOCK:
        _CANCELLED_OPERATIONS.add(operation_id)
        process_id = _ACTIVE_PROCESSES.get(operation_id)
    if process_id is None:
        return {"attempted": True, "succeeded": True, "process_id": None}
    cleanup = terminate_process_tree(process_id)
    cleanup["process_id"] = process_id
    return cleanup


def is_operation_cancelled(operation_id: str) -> bool:
    with _PROCESS_LOCK:
        return operation_id in _CANCELLED_OPERATIONS


class ToolchainError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        stdout: str = "",
        stderr: str = "",
        exit_code: int | None = None,
        error_code: str = "TOOLCHAIN_ERROR",
        retryable: bool = False,
        stage: str = "execution",
        target: str | None = None,
        command: str | None = None,
        details: dict[str, Any] | None = None,
        remediation: list[str] | None = None,
        attempt_id: str | None = None,
        process_id: int | None = None,
        cleanup: dict[str, Any] | None = None,
    ):
        super().__init__(message)
        self.stdout = stdout
        self.stderr = stderr
        self.exit_code = exit_code
        self.error_code = error_code
        self.retryable = retryable
        self.stage = stage
        self.target = target
        self.command = command
        self.details = details or {}
        self.remediation = remediation or []
        self.attempt_id = attempt_id
        self.process_id = process_id
        self.cleanup = cleanup or {}


def terminate_process_tree(process_id: int) -> dict[str, Any]:
    """Terminate only the process tree created for one toolchain invocation."""
    if process_id <= 0:
        return {"attempted": False, "succeeded": False, "cleanup_attempted": False, "cleanup_succeeded": False, "remaining_process_ids": []}
    if os.name == "nt":
        completed = subprocess.run(
            ["taskkill", "/PID", str(process_id), "/T", "/F"],
            capture_output=True,
            text=True,
            check=False,
        )
        succeeded = completed.returncode == 0
        return {
            "attempted": True,
            "succeeded": succeeded,
            "cleanup_attempted": True,
            "cleanup_succeeded": succeeded,
            "remaining_process_ids": [],
            "output": (completed.stdout or completed.stderr or "").strip()[-2000:],
        }
    try:
        os.kill(process_id, 9)
        return {"attempted": True, "succeeded": True, "cleanup_attempted": True, "cleanup_succeeded": True, "remaining_process_ids": []}
    except ProcessLookupError:
        return {"attempted": True, "succeeded": True, "remaining_process_ids": []}
    except OSError as exc:
        return {"attempted": True, "succeeded": False, "cleanup_attempted": True, "cleanup_succeeded": False, "remaining_process_ids": [process_id], "error": str(exc)}


def write_json_argument_file(prefix: str, payload: Any) -> str:
    GENERATED_DIR.mkdir(parents=True, exist_ok=True)
    path = GENERATED_DIR / f"{prefix}_{uuid.uuid4().hex}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(path)


def load_environment(name: str | None) -> dict[str, Any]:
    if not name:
        return {}
    raise ValueError("Named environments are no longer supported; use project_path and target.")


def resolve_call_options(
    arguments: dict[str, Any],
    *,
    default_target: str = "arsim",
    require_explicit_target: bool = False,
) -> dict[str, str]:
    env_name = arguments.get("environment")
    if env_name is not None and not isinstance(env_name, str):
        raise ValueError("environment must be a string.")
    env = load_environment(env_name)
    project_config, project_config_path = load_project_config(
        str(arguments.get("project_path") or env.get("project_path") or ""), REPO_ROOT
    )

    explicit_target = arguments.get("target")
    has_target = isinstance(explicit_target, str) and bool(explicit_target.strip())
    has_environment = isinstance(env_name, str) and bool(env_name.strip())
    if require_explicit_target and not (has_target or has_environment):
        raise ValueError(
            "Target-changing tools require an explicit non-empty target or environment."
        )

    def pick(name: str, default: str) -> str:
        value = arguments.get(name)
        if value not in (None, ""):
            if name == "project_path" and project_config_path:
                return project_config["project_path"]
            return str(value)
        project_value = project_config.get(name)
        if project_value not in (None, ""):
            return str(project_value)
        env_value = env.get(name)
        if env_value not in (None, ""):
            return str(env_value)
        return default

    return {
        "target": pick("target", default_target),
        "project_path": pick("project_path", DEFAULT_PROJECT_PATH),
        "config": pick("config", DEFAULT_CONFIG),
        "targets_path": str(arguments.get("targets_path") or project_config_path or env.get("targets_path") or DEFAULT_TARGETS_PATH),
        "toolchain": pick("toolchain", ""),
        "toolchains_path": pick("toolchains_path", DEFAULT_TOOLCHAINS_PATH),
        "project_config_path": str(project_config_path or ""),
    }


def run_plc_toolchain(
    command: str,
    *,
    target: str = "arsim",
    project_path: str = DEFAULT_PROJECT_PATH,
    config: str = DEFAULT_CONFIG,
    targets_path: str = DEFAULT_TARGETS_PATH,
    toolchain: str = "",
    toolchains_path: str = DEFAULT_TOOLCHAINS_PATH,
    package_path: str | None = None,
    transfer_pil_path: str | None = None,
    writes_path: str | None = None,
    suite_path: str | None = None,
    case_name: str | None = None,
    logger_type: str | None = None,
    logger_name: str | None = None,
    logger_format: str | None = None,
    output_path: str | None = None,
    pvi_variables: list[str] | None = None,
    opcua_node_ids: list[str] | None = None,
    build_ruc_package: bool = False,
    execute: bool = False,
    force_arsim_download: bool = False,
    bypass_download_safety: bool = False,
    strict_download_check: bool | None = None,
    settle_ms: int | None = None,
    start_wait_seconds: int | None = None,
    timeout_seconds: int = 60,
    operation_id: str | None = None,
    download_deadline: float | None = None,
) -> dict[str, Any]:
    operation_id = operation_id or _CURRENT_OPERATION_ID.get() or uuid.uuid4().hex
    if command in {"Build", "RunArsimClosedLoop"} and (not project_path or not config):
        raise ToolchainError(
            "Project path and Automation Studio config are required for this command.",
            error_code="PROJECT_CONFIG_REQUIRED",
            stage="configuration",
            target=target,
            command=command,
            attempt_id=operation_id,
            remediation=["Select an environment with explicit project_path and config, or pass both arguments."],
        )
    if command == "DescribePackage":
        from br_plc_toolchain.services.ruc_package import describe_ruc_package

        try:
            return describe_ruc_package(
                package_path=package_path,
                project_path=project_path or None,
                config=config,
                transfer_pil_path=transfer_pil_path,
                repo_root=REPO_ROOT,
            )
        except Exception as exc:
            raise ToolchainError(
                str(exc),
                error_code="RUC_PACKAGE_ERROR",
                stage="package",
                target=target,
                command=command,
                attempt_id=operation_id,
                remediation=["Verify the RUC package path or build with build_ruc_package=true first."],
            ) from exc
    if command == "Build":
        from br_plc_toolchain.services.as_build import build_as_project

        try:
            return build_as_project(
                project_path=project_path,
                config=config,
                toolchain=toolchain or None,
                toolchains_path=toolchains_path or None,
                build_ruc_package=build_ruc_package,
                timeout_seconds=timeout_seconds,
                operation_id=operation_id,
                repo_root=REPO_ROOT,
                is_cancelled=lambda: is_operation_cancelled(operation_id),
            )
        except TimeoutError as exc:
            raise ToolchainError(
                str(exc),
                error_code="TOOLCHAIN_TIMEOUT",
                retryable=True,
                stage="build",
                target=target,
                command=command,
                attempt_id=operation_id,
                remediation=["Increase timeout_seconds or inspect the project build log."],
            ) from exc
        except Exception as exc:
            msg = str(exc)
            code = "OPERATION_CANCELLED" if msg.startswith("OPERATION_CANCELLED") else "BUILD_FAILED"
            raise ToolchainError(
                msg,
                error_code=code,
                retryable=False,
                stage="build",
                target=target,
                command=command,
                attempt_id=operation_id,
                remediation=["Verify project_path, config, and Automation Studio toolchain paths."],
            ) from exc
    args = [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(PLC_TOOLCHAIN),
        "-Command",
        command,
        "-Target",
        target,
        "-ProjectPath",
        project_path,
        "-Config",
        config,
        "-TargetsPath",
        targets_path,
        "-ToolchainsPath",
        toolchains_path,
        "-OperationId",
        operation_id,
    ]
    if toolchain:
        args.extend(["-Toolchain", toolchain])
    if package_path:
        args.extend(["-PackagePath", package_path])
    if transfer_pil_path:
        args.extend(["-TransferPilPath", transfer_pil_path])
    if writes_path:
        args.extend(["-WritesPath", writes_path])
    if suite_path:
        args.extend(["-SuitePath", suite_path])
    if case_name:
        args.extend(["-CaseName", case_name])
    if logger_type:
        args.extend(["-LoggerType", logger_type])
    if logger_name:
        args.extend(["-LoggerName", logger_name])
    if logger_format:
        args.extend(["-Format", logger_format])
    if output_path:
        args.extend(["-OutputPath", output_path])
    if pvi_variables:
        args.extend(["-PviVariable", ",".join(pvi_variables)])
    if opcua_node_ids:
        for nid in opcua_node_ids:
            args.extend(["-OpcUaNodeId", nid])
    if build_ruc_package:
        args.append("-BuildRucPackage")
    if execute:
        args.append("-Execute")
    if force_arsim_download:
        args.append("-ForceArsimDownload")
    if bypass_download_safety:
        args.append("-BypassDownloadSafety")
    if strict_download_check is not None:
        args.extend(["-StrictDownloadCheck", "true" if strict_download_check else "false"])
    if start_wait_seconds is not None:
        args.extend(["-StartWaitSeconds", str(start_wait_seconds)])
    if settle_ms is not None:
        args.extend(["-SettleMs", str(settle_ms)])
    if command == "Probe":
        args.extend(["-ProbeWaitSeconds", str(max(1, timeout_seconds // 2))])

    if command == "Download":
        deadline = download_deadline if download_deadline is not None else time.monotonic() + timeout_seconds
        return download.supervise(args, target, operation_id, deadline)

    try:
        process = subprocess.Popen(
            args,
            cwd=REPO_ROOT,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except OSError as exc:
        raise ToolchainError(
            f"Could not start PLC toolchain: {exc}",
            error_code="TOOLCHAIN_NOT_FOUND",
            stage="startup",
            target=target,
            command=command,
            attempt_id=operation_id,
            remediation=["Run plc_doctor and verify PowerShell and the selected toolchain."],
        ) from exc

    with _PROCESS_LOCK:
        if operation_id in _CANCELLED_OPERATIONS:
            cleanup = terminate_process_tree(process.pid)
            raise ToolchainError(
                f"PLC toolchain command '{command}' was cancelled before execution.",
                error_code="OPERATION_CANCELLED",
                stage="cancelled",
                target=target,
                command=command,
                attempt_id=operation_id,
                process_id=process.pid,
                cleanup=cleanup,
            )
        _ACTIVE_PROCESSES[operation_id] = process.pid
    cancelled = False
    try:
        stdout, stderr = process.communicate(timeout=timeout_seconds)
    except subprocess.TimeoutExpired as exc:
        cleanup = terminate_process_tree(process.pid)
        try:
            stdout, stderr = process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            stdout, stderr = process.communicate()
        probe_log_path = REPO_ROOT / "var" / f"probe_{target}_{operation_id}.log"
        probe_log = ""
        if command == "Probe":
            try:
                probe_log = probe_log_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                pass
        cleanup = {
            **cleanup,
            "last_log_lines": (probe_log or ((stdout or "") + "\n" + (stderr or ""))).splitlines()[-40:],
        }
        raise ToolchainError(
            f"PLC toolchain command '{command}' timed out after {timeout_seconds}s.",
            stdout=stdout or str(exc.stdout or ""),
            stderr=stderr or str(exc.stderr or ""),
            error_code="TOOLCHAIN_TIMEOUT",
            retryable=command in {"Probe", "ReadPvi", "VerifyOpcUa"},
            stage="execution",
            target=target,
            command=command,
            attempt_id=operation_id,
            process_id=process.pid,
            cleanup=cleanup,
            details={"log_path": str(probe_log_path)} if probe_log else {},
            remediation=[
                "Re-probe the target before attempting another state-changing operation.",
                "Treat the deployment state as unknown if the target cannot be reached.",
            ],
        ) from exc
    finally:
        with _PROCESS_LOCK:
            _ACTIVE_PROCESSES.pop(operation_id, None)
            cancelled = operation_id in _CANCELLED_OPERATIONS
            _CANCELLED_OPERATIONS.discard(operation_id)

    stdout = (stdout or "").strip()
    stderr = (stderr or "").strip()
    if cancelled or is_operation_cancelled(operation_id):
        raise ToolchainError(
            f"PLC toolchain command '{command}' was cancelled.",
            stdout=stdout,
            stderr=stderr,
            exit_code=process.returncode,
            error_code="OPERATION_CANCELLED",
            stage="cancelled",
            target=target,
            command=command,
            attempt_id=operation_id,
            remediation=["Re-probe the target before starting another state-changing operation."],
        )

    if not stdout:
        raise ToolchainError(
            "PLC toolchain returned no JSON output.",
            stdout=stdout,
            stderr=stderr,
            exit_code=process.returncode,
            error_code="TOOLCHAIN_NO_OUTPUT",
            target=target,
            command=command,
            attempt_id=operation_id,
        )

    try:
        data = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise ToolchainError(
            f"PLC toolchain returned invalid JSON: {exc}",
            stdout=stdout,
            stderr=stderr,
            exit_code=process.returncode,
            error_code="TOOLCHAIN_INVALID_JSON",
            target=target,
            command=command,
            attempt_id=operation_id,
        ) from exc

    if stderr:
        data.setdefault("stderr", stderr)
    data.setdefault("process_exit_code", process.returncode)
    data.setdefault("attempt_id", operation_id)
    data.setdefault("process_id", process.pid)
    return data


def summarize(command: str, data: dict[str, Any]) -> str:
    if command == "Doctor":
        checks = data.get("checks") or []
        passed = sum(1 for item in checks if item.get("ok"))
        return f"doctor {'OK' if data.get('ok') else 'FAILED'}: {passed}/{len(checks)} checks passed"
    if command == "ValidateEnvironment":
        checks = data.get("checks") or []
        passed = sum(1 for item in checks if item.get("ok"))
        return f"environment {'OK' if data.get('ok') else 'FAILED'}: {passed}/{len(checks)} checks passed"
    if command == "ListReports":
        return f"listed {data.get('count', 0)} report(s)"
    if command == "ReadReportSummary":
        report = data.get("summary") or {}
        return f"report {report.get('name')} is {'PASS' if report.get('ok') else 'FAIL'}"
    if command == "FindLibraryForSymbol":
        matches = data.get("matches") or []
        return f"found {len(matches)} library candidate(s) for {data.get('symbol')}"
    if command == "PlanLibraryAdd":
        additions = data.get("libraries_to_add") or []
        if data.get("ok"):
            return f"plan adds {len(additions)} library/libraries"
        return "; ".join(str(item) for item in (data.get("errors") or [])) or "library plan failed"
    if command == "AddProjectLibrary":
        if data.get("already_satisfied"):
            return f"library {data.get('requested_library')} is already present"
        if data.get("rollback", {}).get("ok"):
            return "validation build failed; library transaction rolled back"
        if data.get("executed"):
            return f"added {len(data.get('added_libraries') or [])} library/libraries"
        return "; ".join(str(item) for item in (data.get("errors") or [])) or "library add was not executed"
    if command in ("ListVariables", "SearchVariables"):
        variables = data.get("variables") or []
        source = data.get("catalog_source") or "unknown"
        confidence = data.get("confidence") or "unknown"
        return f"{len(variables)} variable(s), source={source}, confidence={confidence}"
    if command == "Probe":
        return " / ".join(
            str(v)
            for v in [data.get("cpu_type"), data.get("ar_version"), data.get("plc_status")]
            if v
        )
    if command == "CheckDownload":
        if data.get("ok"):
            package = data.get("package") or {}
            probe = data.get("probe") or {}
            return f"download allowed: package {package.get('cpu_type')} -> target {probe.get('cpu_type')}"
        reasons = data.get("reasons") or []
        return "; ".join(str(r) for r in reasons) or "download check failed"
    if command == "ReadPvi":
        variables = data.get("variables") or []
        ok_count = sum(1 for item in variables if "error" not in item)
        return f"read {ok_count}/{len(variables)} PVI variables"
    if command == "ReadLogger":
        if data.get("ok"):
            return f"read {data.get('logger_type')} / {data.get('logger_name')} logger to {data.get('format')}"
        return str(data.get("error_summary") or "logger read failed")
    if command == "WritePvi":
        writes = data.get("writes") or []
        ok_count = sum(1 for item in writes if item.get("ok"))
        if not data.get("executed"):
            errors = data.get("errors") or []
            if errors:
                return "write blocked: " + "; ".join(str(item) for item in errors)
            return "write blocked: execute=true is required"
        return f"wrote {ok_count}/{len(writes)} PVI variables"
    if command == "Build":
        errors = data.get("parsed_errors")
        security_risks = data.get("parsed_security_risks")
        warnings = data.get("parsed_warnings")
        if errors is not None:
            if security_risks is not None:
                return f"{errors} error(s), {security_risks} security risk(s), {warnings} warning(s)"
            return f"{errors} error(s), {warnings} warning(s)"
        return str(data.get("summary") or "build completed")
    if command == "StartArsim":
        if data.get("executed") is False:
            return "start blocked: execute=true is required"
        if data.get("started_new_process"):
            return f"started new ARsim (pid={data.get('process_id')})"
        return f"reused existing ARsim (pid={data.get('process_id')})"
    if command == "DescribePackage":
        parts = []
        for k in ("cpu_type", "ar_version", "runtime_type", "config_version"):
            v = data.get(k)
            if v:
                parts.append(str(v))
        return " / ".join(parts) if parts else "package described"
    if command == "Download":
        state = data.get("download_state")
        if state == "transfer_succeeded":
            return "RUC transfer succeeded: " + (data.get("deployment_state") or "transfer_completed")
        if state == "transfer_failed":
            return "RUC transfer failed"
        if state == "unknown":
            return "RUC transfer result is unknown"
        reasons = (data.get("safety_check") or {}).get("reasons") or data.get("reasons") or []
        if reasons:
            return f"blocked: {'; '.join(str(r) for r in reasons)}"
        return "execute not set — dry run" if data.get("ok") else "RUC transfer did not start"
    if command == "VerifyOpcUa":
        results = data.get("results") or []
        ok_count = sum(1 for item in results if item.get("ok"))
        return f"read {ok_count}/{len(results)} OPC UA nodes"
    if command == "RunVerificationSuite":
        method = data.get("method") or "unknown"
        return f"verification {'OK' if data.get('ok') else 'FAILED'} via {method}"
    if command == "RunIoTestCase":
        cases = data.get("cases") or []
        name = cases[0].get("name") if cases else data.get("case_name")
        stage = data.get("failure_stage")
        suffix = f" at {stage}" if stage else ""
        return f"IO test case {name or ''} {'OK' if data.get('ok') else 'FAILED'}{suffix}".strip()
    if command == "RunTestSuite":
        stage = data.get("failure_stage")
        suffix = f" at {stage}" if stage else ""
        return f"IO suite {'OK' if data.get('ok') else 'FAILED'}{suffix}: {data.get('cases_passed', 0)}/{data.get('cases_total', 0)} passed"
    if command == "ResetTestHarness":
        reset = data.get("reset") or data
        return f"test harness reset {'OK' if reset.get('ok') else 'FAILED'}"
    if command == "RunArsimClosedLoop":
        download = data.get("download") or {}
        if download.get("executed"):
            return f"ARsim closed loop {'OK' if data.get('ok') else 'FAILED'}"
        return "ARsim build/check completed; execute not set, no download performed"
    if command == "GetTargetConfig":
        target_config = data.get("target_config") or {}
        return f"{target_config.get('ip')} / {target_config.get('role')}"
    if command == "ListTargets":
        targets = data.get("targets") or []
        return f"{len(targets)} target(s) configured"
    if command == "ListEnvironments":
        environments = data.get("environments") or []
        return f"{len(environments)} environment(s) configured"
    return str(data.get("summary") or command)


def collect_logs(data: dict[str, Any]) -> list[str]:
    logs: list[str] = []
    for key in ("log_path", "pil_path", "output_path", "nodes_file", "variables_file", "writes_file", "suite_path", "report_path", "catalog_path", "transaction_path"):
        value = data.get(key)
        if value:
            if key == "output_path" and data.get("output_exists") is not True:
                continue
            logs.append(str(value))

    for nested_key in (
        "probe",
        "package",
        "safety_check",
        "build",
        "start_arsim",
        "target_probe",
        "download_check",
        "download",
        "verification",
        "opcua",
        "pvi",
        "reset",
        "suite_reset",
        "final_reset",
    ):
        nested = data.get(nested_key)
        if isinstance(nested, dict):
            logs.extend(collect_logs(nested))

    seen: set[str] = set()
    unique: list[str] = []
    for item in logs:
        if item not in seen:
            seen.add(item)
            unique.append(item)
    return unique


def collect_warnings(data: dict[str, Any]) -> list[str]:
    warnings: list[str] = []
    raw = data.get("warnings")
    if isinstance(raw, list):
        warnings.extend(str(item) for item in raw)
    elif raw:
        warnings.append(str(raw))

    reasons = data.get("reasons")
    if data.get("ok") is False and isinstance(reasons, list):
        warnings.extend(str(item) for item in reasons)

    error = data.get("error")
    if data.get("ok") is False and error:
        warnings.append(str(error))
    return warnings


def next_actions(tool: str, data: dict[str, Any]) -> list[str]:
    if tool == "plc_doctor" and not data.get("ok"):
        return ["Fix failed doctor checks before build, download, or runtime verification."]
    if tool == "plc_validate_environment" and not data.get("ok"):
        return ["Correct the selected project, config, target, or targets file before continuing."]
    if tool == "plc_list_reports" and data.get("ok"):
        return ["Use plc_read_report_summary with a returned report_path for compact details."]
    if tool == "plc_find_library_for_symbol" and data.get("ok"):
        return ["Use plc_plan_project_library with the selected exact library name before modifying the project."]
    if tool == "plc_plan_project_library" and data.get("ok"):
        return ["Review libraries_to_add, then call plc_add_project_library with execute=true."]
    if tool == "plc_add_project_library" and data.get("ok"):
        if data.get("validated_by_build"):
            return ["Review the build result and project diff before continuing with download or runtime verification."]
        return ["Run plc_build_project before downloading or testing the changed project."]
    if tool == "plc_add_project_library" and not data.get("ok"):
        if data.get("rollback", {}).get("ok"):
            return ["Review the validation build errors; the library transaction has already been rolled back."]
        return ["Review library candidates, Technology Package compatibility, execute=true, and transaction errors before retrying."]
    if tool == "plc_probe_target" and data.get("ok"):
        return ["Run plc_check_download before any download."]
    if tool == "plc_check_download" and data.get("ok"):
        return ["A download may be attempted only with an explicit execute=true download tool."]
    if tool == "plc_check_download" and not data.get("ok"):
        if data.get("decision") in {"manual_intervention", "unknown"}:
            return ["Do not retry automatically. Rebuild the complete RUC package, verify target connectivity, and inspect the PVITransfer log."]
        return ["Do not download. Fix the reported package/target mismatch first."]
    if tool == "plc_read_pvi" and not data.get("ok"):
        return ["Check PVI Manager, target reachability, and variable whitelist names."]
    if tool == "plc_read_logger" and data.get("ok"):
        return ["Open the generated logger report path for detailed diagnostics."]
    if tool == "plc_read_logger" and not data.get("ok"):
        return ["Check target reachability, project logger.enabled configuration, and the PVITransfer log path."]
    if tool == "plc_write_pvi" and not data.get("ok"):
        return ["Do not retry writes until execute=true, target role, PVI write policy, and variable names have been checked."]
    if tool in ("plc_run_io_test_case", "plc_run_test_suite") and data.get("ok"):
        return ["Review the generated IO test report for writes, readback, checks, and restore results."]
    if tool in ("plc_run_io_test_case", "plc_run_test_suite") and not data.get("ok"):
        return ["Review the generated IO test report and confirm restore/reset completed before retrying."]
    if tool == "plc_reset_test_harness" and not data.get("ok"):
        return ["Check PVI connectivity and pvi.restore_writes before running IO tests."]
    if tool == "plc_build_project" and data.get("ok"):
        return ["Run plc_describe_ruc_package to inspect the built RUC package, then plc_check_download."]
    if tool == "plc_build_project" and not data.get("ok"):
        return ["Review the build error lines and fix the project before rebuilding."]
    if tool == "plc_start_arsim" and data.get("ok"):
        return ["Run plc_probe_target to verify the ARsim is ready."]
    if tool == "plc_start_arsim" and data.get("error_code") == "APPLICATION_NOT_READY":
        return ["Do not run tests. Confirm PLC status, bAlive, interface version, and stage marker first."]
    if tool == "plc_describe_ruc_package" and data.get("ok"):
        return ["Run plc_check_download to verify compatibility before downloading."]
    if tool == "plc_download_ruc" and data.get("next_action"):
        return [data["next_action"]]
    if tool == "plc_verify_opcua" and not data.get("ok"):
        return ["Check OPC UA server status on the target, node IDs, and network connectivity. Try plc_read_pvi as a fallback."]
    if tool == "plc_run_arsim_closed_loop" and data.get("ok"):
        download = data.get("download") or {}
        if download.get("executed"):
            return ["Review the generated report path for build, download, and verification details."]
        return ["Re-run with execute=true if you want to download after reviewing the safety check."]
    if tool == "plc_run_verification_suite" and not data.get("ok"):
        return ["Review OPC UA and PVI results in the generated report."]
    return []


def wrap_result(tool: str, command: str, data: dict[str, Any], target: str) -> dict[str, Any]:
    error_codes = data.get("error_codes") if isinstance(data.get("error_codes"), list) else []
    error_code = data.get("error_code") or (error_codes[0] if error_codes else None)
    retryable = bool(data.get("retryable", error_code in {"TARGET_PROBE_INVALID", "LOCK_CONFLICT"}))
    stage = data.get("stage") or data.get("deployment_state")
    if not stage and error_code:
        stage = "configuration" if error_code in {"PROJECT_CONFIG_REQUIRED", "ARSIM_LOADER_REQUIRED", "TOOLCHAIN_NOT_CONFIGURED", "CONFIGURATION_ERROR"} else "validation"
    actions = next_actions(tool, data)
    return {
        "ok": bool(data.get("ok")),
        "tool": tool,
        "command": command,
        "target": target,
        "error_code": error_code,
        "retryable": retryable,
        "stage": stage,
        "attempt_id": data.get("attempt_id"),
        "summary": summarize(command, data),
        "data": data,
        "logs": collect_logs(data),
        "warnings": collect_warnings(data),
        "remediation": actions,
        "next_actions": actions,
    }


def _load_plc_logger_module():
    tools_root = str(REPO_ROOT / "tools")
    if tools_root not in sys.path:
        sys.path.insert(0, tools_root)
    import plc_logger_read

    return plc_logger_read


def run_library_manager(
    command: str,
    options: dict[str, str],
    *,
    symbol: str | None = None,
    library: str | None = None,
    version: str | None = None,
    transaction_id: str | None = None,
    execute: bool = False,
    timeout_seconds: int = 60,
) -> dict[str, Any]:
    args = [
        sys.executable,
        str(AS_LIBRARY_MANAGER),
        command,
        "--repo-root",
        str(REPO_ROOT),
        "--project-path",
        options["project_path"],
        "--targets-file",
        options["targets_path"],
        "--toolchains-file",
        options["toolchains_path"],
    ]
    resolved_toolchain = _resolve_toolchain_arguments(options)
    args.extend(["--toolchain", resolved_toolchain.id])
    for root in resolved_toolchain.library_roots:
        args.extend(["--library-root", str(root)])
    if symbol:
        args.extend(["--symbol", symbol])
    if library:
        args.extend(["--library", library])
    if version:
        args.extend(["--version", version])
    if transaction_id:
        args.extend(["--transaction-id", transaction_id])
    if execute:
        args.append("--execute")

    completed = subprocess.run(
        args,
        cwd=REPO_ROOT,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        timeout=timeout_seconds,
        check=False,
    )
    stdout = (completed.stdout or "").strip()
    stderr = (completed.stderr or "").strip()
    if not stdout:
        raise ToolchainError(
            "Automation Studio library manager returned no JSON output.",
            stdout=stdout,
            stderr=stderr,
            exit_code=completed.returncode,
        )
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise ToolchainError(
            f"Automation Studio library manager returned invalid JSON: {exc}",
            stdout=stdout,
            stderr=stderr,
            exit_code=completed.returncode,
        ) from exc
    if stderr:
        data.setdefault("stderr", stderr)
    data.setdefault("process_exit_code", completed.returncode)
    return data

# Modular tool handlers (re-exported for backwards compatibility)
from handlers.build import (
    plc_build_project,
    plc_describe_ruc_package,
)
from handlers.download import (
    plc_check_download,
    plc_download_ruc,
)
from handlers.library import (
    plc_find_library_for_symbol,
    plc_plan_project_library,
    plc_add_project_library,
)
from handlers.arsim import (
    _normalize_run_state,
    _query_arsim_health,
    _warmstart_arsim_to_run,
    plc_start_arsim,
    plc_check_arsim_occupancy,
    plc_provision_arsim,
    plc_manage_arsim,
)
from handlers.project import (
    _resolve_toolchain_arguments,
    plc_list_toolchains,
    plc_get_toolchain,
    plc_get_target_config,
    plc_list_targets,
    plc_list_environments,
    run_symbol_index,
    plc_list_variables,
    plc_search_variables,
    plc_inspect_project,
    plc_init_project_config,
)
from handlers.diagnostics import (
    plc_read_logger,
    diagnostic_options,
    plc_doctor,
    plc_validate_environment,
    plc_list_reports,
    plc_read_report_summary,
    plc_verify_opcua,
    plc_run_arsim_closed_loop,
    plc_run_verification_suite,
    plc_run_io_test_case,
    plc_run_test_suite,
    plc_reset_test_harness,
)
from handlers.runtime import (
    plc_probe_target,
    plc_read_pvi,
    _parse_variable_specs,
    _dedupe_variable_strings,
    _legacy_read_batch,
    plc_read_pvi_batch,
    plc_write_pvi,
    _ensure_runtime_target,
    _runtime_ref,
    plc_discover_runtime_target,
    plc_runtime_health,
    plc_save_runtime_target,
    plc_list_runtime_tasks,
    plc_list_runtime_variables,
    plc_get_runtime_variable_info,
    plc_read_runtime_variable,
    plc_start_pvi_trace,
    plc_get_pvi_trace_status,
    plc_read_pvi_trace,
    plc_stop_pvi_trace,
    plc_open_test_session,
    plc_close_test_session,
    plc_write_runtime_variable,
    plc_write_pvi_batch,
    plc_control_runtime,
)


TOOLS = {
    "plc_check_arsim_occupancy": plc_check_arsim_occupancy,
    "plc_provision_arsim": plc_provision_arsim,
    "plc_manage_arsim": plc_manage_arsim,
    "plc_inspect_project": plc_inspect_project,
    "plc_init_project_config": plc_init_project_config,
    "plc_doctor": plc_doctor,
    "plc_validate_environment": plc_validate_environment,
    "plc_list_reports": plc_list_reports,
    "plc_read_report_summary": plc_read_report_summary,
    "plc_build_project": plc_build_project,
    "plc_find_library_for_symbol": plc_find_library_for_symbol,
    "plc_plan_project_library": plc_plan_project_library,
    "plc_add_project_library": plc_add_project_library,
    "plc_start_arsim": plc_start_arsim,
    "plc_probe_target": plc_probe_target,
    "plc_describe_ruc_package": plc_describe_ruc_package,
    "plc_check_download": plc_check_download,
    "plc_download_ruc": plc_download_ruc,
    "plc_get_download_result": download_recovery.plc_get_download_result,
    "plc_verify_opcua": plc_verify_opcua,
    "plc_read_pvi": plc_read_pvi,
    "plc_read_pvi_batch": plc_read_pvi_batch,
    "plc_read_logger": plc_read_logger,
    "plc_write_pvi": plc_write_pvi,
    "plc_run_arsim_closed_loop": plc_run_arsim_closed_loop,
    "plc_run_verification_suite": plc_run_verification_suite,
    "plc_run_io_test_case": plc_run_io_test_case,
    "plc_run_test_suite": plc_run_test_suite,
    "plc_reset_test_harness": plc_reset_test_harness,
    "plc_get_target_config": plc_get_target_config,
    "plc_list_targets": plc_list_targets,
    "plc_list_environments": plc_list_environments,
    "plc_list_toolchains": plc_list_toolchains,
    "plc_get_toolchain": plc_get_toolchain,
    "plc_list_variables": plc_list_variables,
    "plc_search_variables": plc_search_variables,
    "plc_discover_runtime_target": plc_discover_runtime_target,
    "plc_save_runtime_target": plc_save_runtime_target,
    "plc_runtime_health": plc_runtime_health,
    "plc_list_runtime_tasks": plc_list_runtime_tasks,
    "plc_list_runtime_variables": plc_list_runtime_variables,
    "plc_get_runtime_variable_info": plc_get_runtime_variable_info,
    "plc_read_runtime_variable": plc_read_runtime_variable,
    "plc_start_pvi_trace": plc_start_pvi_trace,
    "plc_get_pvi_trace_status": plc_get_pvi_trace_status,
    "plc_read_pvi_trace": plc_read_pvi_trace,
    "plc_stop_pvi_trace": plc_stop_pvi_trace,
    "plc_open_test_session": plc_open_test_session,
    "plc_close_test_session": plc_close_test_session,
    "plc_write_runtime_variable": plc_write_runtime_variable,
    "plc_write_pvi_batch": plc_write_pvi_batch,
    "plc_control_runtime": plc_control_runtime,
}
