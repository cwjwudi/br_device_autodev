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


def plc_probe_target(arguments: dict[str, Any]) -> dict[str, Any]:
    options = resolve_call_options(arguments, default_target="arsim")
    target = options["target"]
    data = run_plc_toolchain(
        "Probe",
        target=target,
        project_path=options["project_path"],
        config=options["config"],
        targets_path=options["targets_path"],
        toolchain=options["toolchain"],
        toolchains_path=options["toolchains_path"],
        timeout_seconds=int(arguments.get("timeout_seconds") or 60),
    )
    return wrap_result("plc_probe_target", "Probe", data, target)


def plc_read_pvi(arguments: dict[str, Any]) -> dict[str, Any]:
    """Compatibility wrapper for the legacy PVI CLI read shape."""
    options = resolve_call_options(arguments, default_target="arsim")
    target = options["target"]
    pvi_variables = arguments.get("pvi_variables")
    if pvi_variables is not None and not isinstance(pvi_variables, list):
        raise ValueError("pvi_variables must be an array of strings.")
    if pvi_variables:
        batch = _legacy_read_batch({**arguments, "variables": pvi_variables}, target=target)
        compact_variables = [
            {"name": name, **item} for name, item in batch["values"].items()
        ] + [
            {"name": name, "error": error} for name, error in batch["errors"].items()
        ]
        data = {
            "command": "ReadPvi",
            "ok": batch["ok"],
            "variables": compact_variables,
        }
        return wrap_result("plc_read_pvi", "ReadPvi", data, target)
    data = run_plc_toolchain(
        "ReadPvi",
        target=target,
        project_path=options["project_path"],
        config=options["config"],
        targets_path=options["targets_path"],
        toolchain=options["toolchain"],
        toolchains_path=options["toolchains_path"],
        pvi_variables=[str(item) for item in pvi_variables] if pvi_variables else None,
        timeout_seconds=int(arguments.get("timeout_seconds") or 60),
    )
    return wrap_result("plc_read_pvi", "ReadPvi", data, target)


def _parse_variable_specs(specs: Any, *, limit: int) -> list[Any]:
    from br_plc_toolchain.backends.pvi import parse_variable_ref

    if not isinstance(specs, list) or not specs:
        raise ValueError("variables must be a non-empty array of strings.")
    if len(specs) > limit:
        raise ValueError(f"variables may contain at most {limit} items.")
    refs = []
    seen: set[str] = set()
    for item in specs:
        if not isinstance(item, str):
            raise ValueError("variables must contain only strings.")
        ref = parse_variable_ref(item)
        if ref.canonical not in seen:
            seen.add(ref.canonical)
            refs.append(ref)
    return refs


def _dedupe_variable_strings(specs: Any, *, limit: int) -> list[str]:
    if not isinstance(specs, list) or not specs:
        raise ValueError("variables must be a non-empty array of strings.")
    if len(specs) > limit:
        raise ValueError(f"variables may contain at most {limit} items.")
    result: list[str] = []
    seen: set[str] = set()
    for item in specs:
        if not isinstance(item, str) or not item.strip():
            raise ValueError("variables must contain only non-empty strings.")
        value = item.strip()
        if value not in seen:
            seen.add(value)
            result.append(value)
    return result


def _legacy_read_batch(arguments: dict[str, Any], *, target: str) -> dict[str, Any]:
    options = resolve_call_options(arguments, default_target="arsim")
    pvi_variables = arguments.get("variables")
    if pvi_variables is None:
        pvi_variables = arguments.get("pvi_variables")
    if not isinstance(pvi_variables, list) or not pvi_variables:
        raise ValueError("variables must be a non-empty array of strings for the legacy backend.")
    environment = load_environment(arguments.get("environment"))
    ip = str(arguments.get("ip") or environment.get("ip") or "").strip()
    if ip:
        # The compatibility backend intentionally reuses the small legacy
        # reader without routing through PowerShell's project whitelist. MCP
        # already has an explicit variable list and the runtime profile is the
        # authoritative read policy for dynamically discovered targets.
        from br_plc_toolchain.config import resolve_toolchain
        from br_plc_toolchain.config.loader import create_ephemeral_target_config
        from br_plc_toolchain.policy import RuntimePolicy

        role = arguments.get("declared_role") or environment.get("declared_role")
        config = create_ephemeral_target_config(ip=ip, name=target, declared_role=role)
        policy = RuntimePolicy()
        denied: dict[str, str] = {}
        allowed: list[str] = []
        for item in pvi_variables:
            name = str(item)
            decision = policy.authorize_read(config=config, variable=name)
            if decision.allowed:
                allowed.append(name)
            else:
                denied[name] = "; ".join(decision.reasons)

        data: dict[str, Any] = {"ok": False, "variables": []}
        if allowed:
            selected = resolve_toolchain(
                options["toolchain"] or None,
                registry_path=options["toolchains_path"],
            )
            command = [
                sys.executable,
                str(REPO_ROOT / "tools" / "pvi_read.py"),
                "--ip",
                ip,
                "--cpu-name",
                target,
                "--connect-wait-ms",
                "3000",
                "--variable-wait-ms",
                "300",
            ]
            if selected.pvi_dll_dir:
                command.extend(["--pvi-dll-dir", str(selected.pvi_dll_dir)])
            for name in allowed:
                command.extend(["--variable", name])
            completed = subprocess.run(
                command,
                cwd=REPO_ROOT,
                text=True,
                encoding="utf-8",
                errors="replace",
                capture_output=True,
                timeout=int(arguments.get("timeout_seconds") or 60),
                check=False,
            )
            try:
                data = json.loads((completed.stdout or "").strip())
            except json.JSONDecodeError as exc:
                raise ToolchainError(
                    f"Legacy PVI reader returned invalid JSON: {exc}",
                    stdout=completed.stdout,
                    stderr=completed.stderr,
                    exit_code=completed.returncode,
                ) from exc
        data.setdefault("variables", [])
        data["variables"].extend(
            {"name": name, "error": error} for name, error in denied.items()
        )
        data["ok"] = bool(data["variables"]) and all(
            not item.get("error") for item in data["variables"]
        )
    else:
        data = run_plc_toolchain(
            "ReadPvi",
            target=target,
            project_path=options["project_path"],
            config=options["config"],
            targets_path=options["targets_path"],
            toolchain=options["toolchain"],
            toolchains_path=options["toolchains_path"],
            pvi_variables=[str(item) for item in pvi_variables],
            timeout_seconds=int(arguments.get("timeout_seconds") or 60),
        )
    values: dict[str, dict[str, Any]] = {}
    errors: dict[str, str] = {}
    for item in data.get("variables") or []:
        name = str(item.get("name") or item.get("variable") or "")
        if not name:
            continue
        if item.get("error"):
            errors[name] = str(item["error"])
        else:
            values[name] = {
                "value": item.get("value"),
                "type": item.get("type") or "unknown",
            }
    for index, error in enumerate(data.get("errors") or []):
        errors[f"request[{index}]"] = str(error)
    return {
        "ok": bool(data.get("ok")) and not errors,
        "target": target,
        "count": len(values) + len(errors),
        "values": values,
        "errors": errors,
    }


def plc_read_pvi_batch(arguments: dict[str, Any]) -> dict[str, Any]:
    backend = str(arguments.get("backend") or "runtime").lower()
    if backend not in {"runtime", "legacy"}:
        raise ValueError("backend must be 'runtime' or 'legacy'.")
    specs = arguments.get("variables")
    if backend == "runtime":
        refs = _parse_variable_specs(specs, limit=128)
        service, target = _ensure_runtime_target(arguments)
        return service.read_many(target, refs)
    variable_specs = _dedupe_variable_strings(specs, limit=128)
    options = resolve_call_options(arguments, default_target="arsim")
    return _legacy_read_batch(
        {**arguments, "variables": variable_specs},
        target=options["target"],
    )


def _load_plc_logger_module():
    tools_root = str(REPO_ROOT / "tools")
    if tools_root not in sys.path:
        sys.path.insert(0, tools_root)
    import plc_logger_read

    return plc_logger_read


def plc_read_logger(arguments: dict[str, Any]) -> dict[str, Any]:
    from br_plc_toolchain.config import resolve_toolchain

    options = resolve_call_options(arguments, default_target="arsim")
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
            candidate = REPO_ROOT / candidate
        targets_file = candidate.resolve()
        config = json.loads(targets_file.read_text(encoding="utf-8-sig"))
    elif _RUNTIME_SERVICE is not None:
        try:
            runtime_target, runtime_config = _RUNTIME_SERVICE._resolve(target)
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

    logger_mod = _load_plc_logger_module()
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
            repo_root=REPO_ROOT,
        )
        return wrap_result("plc_read_logger", "ReadLoggerAggregate", data, target)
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
        repo_root=REPO_ROOT,
    )
    return wrap_result("plc_read_logger", "ReadLogger", data, target)


def plc_write_pvi(arguments: dict[str, Any]) -> dict[str, Any]:
    options = resolve_call_options(
        arguments, default_target="arsim", require_explicit_target=True
    )
    target = options["target"]
    writes = arguments.get("writes")
    if not isinstance(writes, list) or not writes:
        raise ValueError("writes must be a non-empty array of {variable, value} objects.")
    writes_path = write_json_argument_file(f"mcp_write_pvi_{target}", writes)
    execute = arguments.get("execute") is True
    data = run_plc_toolchain(
        "WritePvi",
        target=target,
        project_path=options["project_path"],
        config=options["config"],
        targets_path=options["targets_path"],
        toolchain=options["toolchain"],
        toolchains_path=options["toolchains_path"],
        writes_path=writes_path,
        execute=execute,
        timeout_seconds=int(arguments.get("timeout_seconds") or 90),
    )
    return wrap_result("plc_write_pvi", "WritePvi", data, target)


def plc_check_download(arguments: dict[str, Any]) -> dict[str, Any]:
    options = resolve_call_options(arguments, default_target="arsim")
    target = options["target"]
    data = run_plc_toolchain(
        "CheckDownload",
        target=target,
        project_path=options["project_path"],
        config=options["config"],
        targets_path=options["targets_path"],
        toolchain=options["toolchain"],
        toolchains_path=options["toolchains_path"],
        package_path=arguments.get("package_path"),
        transfer_pil_path=arguments.get("transfer_pil_path"),
        force_arsim_download=arguments.get("force_arsim_download") is True,
        bypass_download_safety=arguments.get("bypass_download_safety") is True,
        timeout_seconds=int(arguments.get("timeout_seconds") or 90),
    )
    return wrap_result("plc_check_download", "CheckDownload", data, target)


def plc_build_project(arguments: dict[str, Any]) -> dict[str, Any]:
    options = resolve_call_options(arguments, default_target="arsim")
    target = options["target"]
    build_ruc = bool(arguments.get("build_ruc_package") or False)
    data = run_plc_toolchain(
        "Build",
        target=target,
        project_path=options["project_path"],
        config=options["config"],
        targets_path=options["targets_path"],
        toolchain=options["toolchain"],
        toolchains_path=options["toolchains_path"],
        build_ruc_package=build_ruc,
        timeout_seconds=int(arguments.get("timeout_seconds") or 300),
    )
    return wrap_result("plc_build_project", "Build", data, target)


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


def plc_find_library_for_symbol(arguments: dict[str, Any]) -> dict[str, Any]:
    options = resolve_call_options(arguments, default_target="arsim")
    symbol = str(arguments.get("symbol") or "").strip()
    if not symbol:
        raise ValueError("symbol is required.")
    data = run_library_manager(
        "find",
        options,
        symbol=symbol,
        timeout_seconds=int(arguments.get("timeout_seconds") or 60),
    )
    return wrap_result("plc_find_library_for_symbol", "FindLibraryForSymbol", data, options["target"])


def plc_plan_project_library(arguments: dict[str, Any]) -> dict[str, Any]:
    options = resolve_call_options(arguments, default_target="arsim")
    library = str(arguments.get("library") or "").strip()
    if not library:
        raise ValueError("library is required.")
    version = arguments.get("version")
    data = run_library_manager(
        "plan",
        options,
        library=library,
        version=str(version) if version else None,
        timeout_seconds=int(arguments.get("timeout_seconds") or 60),
    )
    return wrap_result("plc_plan_project_library", "PlanLibraryAdd", data, options["target"])


def plc_add_project_library(arguments: dict[str, Any]) -> dict[str, Any]:
    options = resolve_call_options(arguments, default_target="arsim")
    library = str(arguments.get("library") or "").strip()
    if not library:
        raise ValueError("library is required.")
    version = arguments.get("version")
    execute = arguments.get("execute") is True
    timeout_seconds = int(arguments.get("timeout_seconds") or 300)
    data = run_library_manager(
        "add",
        options,
        library=library,
        version=str(version) if version else None,
        execute=execute,
        timeout_seconds=min(timeout_seconds, 120),
    )

    additions = data.get("added_libraries") or []
    rebuild = arguments.get("rebuild") is not False
    if data.get("ok") and data.get("executed") and additions and rebuild:
        try:
            build = run_plc_toolchain(
                "Build",
                target=options["target"],
                project_path=options["project_path"],
                config=options["config"],
                targets_path=options["targets_path"],
                toolchain=options["toolchain"],
                toolchains_path=options["toolchains_path"],
                timeout_seconds=timeout_seconds,
            )
        except Exception as exc:
            build = {"ok": False, "error": f"validation build could not complete: {exc}"}
        data["build"] = build
        data["validated_by_build"] = bool(build.get("ok"))
        if not build.get("ok"):
            transaction_id = data.get("transaction_id")
            try:
                rollback = run_library_manager(
                    "rollback",
                    options,
                    transaction_id=str(transaction_id) if transaction_id else None,
                    timeout_seconds=60,
                )
            except Exception as exc:
                rollback = {"ok": False, "error": f"rollback could not complete: {exc}"}
            data["rollback"] = rollback
            data["ok"] = False
            data.setdefault("errors", []).append("Automation Studio validation build failed.")
            if not rollback.get("ok"):
                data["errors"].append("Automatic rollback also failed; inspect the transaction before editing the project.")
    elif data.get("ok") and data.get("executed") and additions:
        data["validated_by_build"] = False

    return wrap_result("plc_add_project_library", "AddProjectLibrary", data, options["target"])


def _normalize_run_state(raw_status: Any) -> str | None:
    if raw_status is None:
        return None
    text = str(raw_status).strip()
    if not text:
        return None
    match = re.search(r"RunState\s*=\s*([A-Za-z]+)", text, re.IGNORECASE)
    token = match.group(1).upper() if match else text.upper()
    if re.search(r"\bRUN\b", token):
        return "RUN"
    if re.search(r"\bSERV(?:ICE)?\b", token):
        return "SERV"
    if re.search(r"\bDIAG(?:NOSTIC)?\b", token):
        return "DIAG"
    if re.search(r"\bBOOT\b", token):
        return "BOOT"
    if re.search(r"\bSTOP\b", token):
        return "STOP"
    return token


def _query_arsim_health(arguments: dict[str, Any], options: dict[str, str], target_ip: str | None) -> dict[str, Any] | None:
    try:
        runtime_args = dict(arguments)
        if target_ip and not runtime_args.get("ip"):
            runtime_args["ip"] = target_ip
        if not runtime_args.get("declared_role"):
            runtime_args["declared_role"] = "arsim"
        service, runtime_target = _ensure_runtime_target(runtime_args)
        return service.health(runtime_target)
    except Exception:
        return None


def _warmstart_arsim_to_run(
    arguments: dict[str, Any],
    options: dict[str, str],
    *,
    target_ip: str | None,
    timeout_seconds: float,
    pvi_transfer_exe: str | None = None,
) -> dict[str, Any]:
    from br_plc_toolchain.config import resolve_toolchain

    runtime_args = dict(arguments)
    if target_ip and not runtime_args.get("ip"):
        runtime_args["ip"] = target_ip
    runtime_args["declared_role"] = "arsim"
    service, runtime_target = _ensure_runtime_target(runtime_args)
    resolved_target, _ = service._resolve(runtime_target)
    if resolved_target.role != "arsim":
        raise PermissionError(
            f"Auto-warmstart for readiness=run is strictly limited to arsim targets (got role={resolved_target.role!r})."
        )
    if not pvi_transfer_exe:
        try:
            chain = resolve_toolchain(
                options["toolchain"] or None,
                registry_path=options["toolchains_path"] or None,
            )
            pvi_transfer_exe = str(chain.pvi_transfer_exe)
        except Exception:
            pvi_transfer_exe = None
    restart_result = service.restart_target(
        runtime_target,
        mode="warmstart",
        execute=True,
        timeout_seconds=max(5.0, float(timeout_seconds)),
        pvi_transfer_exe=pvi_transfer_exe,
    )
    deadline = time.monotonic() + max(5.0, min(float(timeout_seconds), 45.0))
    last_health: dict[str, Any] | None = None
    raw_status = restart_result.get("cpu_status") or restart_result.get("status")
    run_state = _normalize_run_state(raw_status)
    while run_state != "RUN" and time.monotonic() < deadline:
        try:
            last_health = service.health(runtime_target)
            raw_status = last_health.get("cpu_status") or raw_status
            run_state = _normalize_run_state(raw_status)
            if run_state == "RUN":
                break
        except Exception:
            pass
        time.sleep(0.5)
    return {
        "restart": restart_result,
        "health": last_health,
        "cpu_status": raw_status,
        "run_state": run_state,
    }


def plc_start_arsim(arguments: dict[str, Any]) -> dict[str, Any]:
    options = resolve_call_options(
        arguments, default_target="arsim", require_explicit_target=True
    )
    target = options["target"]
    readiness = str(arguments.get("readiness") or "process")
    ensure_run = arguments.get("ensure_run") is True
    if readiness not in {"process", "runtime", "run", "application"}:
        raise ValueError("readiness must be one of: process, runtime, run, application")
    effective_readiness = "run" if (ensure_run and readiness == "process") else readiness
    if arguments.get("execute") is not True:
        data = {
            "command": "StartArsim",
            "ok": False,
            "executed": False,
            "errors": ["Starting ARsim requires explicit execute=true."],
        }
        return wrap_result("plc_start_arsim", "StartArsim", data, target)
    timeout_seconds = int(arguments.get("timeout_seconds") or 30)
    data = run_plc_toolchain(
        "StartArsim",
        target=target,
        project_path=options["project_path"],
        config=options["config"],
        targets_path=options["targets_path"],
        toolchain=options["toolchain"],
        toolchains_path=options["toolchains_path"],
        start_wait_seconds=int(arguments.get("start_wait_seconds") or 3),
        timeout_seconds=timeout_seconds,
    )
    data["executed"] = True
    data["readiness_requested"] = effective_readiness
    data["auto_warmstarted"] = False
    data["deployment_state"] = "process_started" if data.get("ok") else "failed"
    if data.get("ok") and effective_readiness in {"runtime", "run", "application"}:
        probe = run_plc_toolchain(
            "Probe",
            target=target,
            project_path=options["project_path"],
            config=options["config"],
            targets_path=options["targets_path"],
            toolchain=options["toolchain"],
            toolchains_path=options["toolchains_path"],
            timeout_seconds=timeout_seconds,
        )
        data["probe"] = probe
        if not probe.get("ok"):
            data["ok"] = False
            data["deployment_state"] = "failed"
            data["error_code"] = "TARGET_PROBE_INVALID"
            data["next_action"] = "Wait for ARsim to reconnect, then run plc_probe_target again."
        else:
            data["deployment_state"] = "runtime_reachable"
            cpu_status = probe.get("plc_status")
            run_state = _normalize_run_state(cpu_status)
            if run_state is None:
                health = _query_arsim_health(arguments, options, data.get("ip"))
                if health:
                    cpu_status = health.get("cpu_status") or cpu_status
                    run_state = _normalize_run_state(cpu_status)
            data["cpu_status"] = cpu_status
            data["run_state"] = run_state
            if effective_readiness == "run" or ensure_run:
                if run_state != "RUN":
                    try:
                        ws = _warmstart_arsim_to_run(
                            arguments,
                            options,
                            target_ip=data.get("ip"),
                            timeout_seconds=max(timeout_seconds, 30),
                        )
                        data["auto_warmstarted"] = True
                        data["warmstart"] = ws.get("restart")
                        if ws.get("cpu_status"):
                            data["cpu_status"] = ws["cpu_status"]
                        if ws.get("run_state"):
                            data["run_state"] = ws["run_state"]
                    except Exception as exc:
                        data["warmstart_error"] = str(exc)
                if data.get("run_state") == "RUN":
                    data["deployment_state"] = "runtime_running"
                else:
                    data["ok"] = False
                    data["deployment_state"] = "failed"
                    data["error_code"] = "ARSIM_NOT_IN_RUN"
                    data["next_action"] = (
                        f"ARsim is in {data.get('run_state') or 'unknown'} mode instead of RUN; "
                        "inspect the PLC logger or run 'plc-cli runtime control --action warmstart --execute'."
                    )
            if data.get("ok") and effective_readiness == "application":
                application_readiness = run_plc_toolchain(
                    "CheckApplicationReadiness",
                    target=target,
                    project_path=options["project_path"],
                    config=options["config"],
                    targets_path=options["targets_path"],
                    toolchain=options["toolchain"],
                    toolchains_path=options["toolchains_path"],
                    timeout_seconds=int(arguments.get("timeout_seconds") or 60),
                )
                data["application_readiness"] = application_readiness
                if application_readiness.get("ok"):
                    data["deployment_state"] = "application_ready"
                else:
                    data["ok"] = False
                    data["deployment_state"] = "failed"
                    data["error_code"] = "APPLICATION_NOT_READY"
                    data["next_action"] = "Confirm PLC status, bAlive, interface version, and stage marker before testing."
    return wrap_result("plc_start_arsim", "StartArsim", data, target)


def plc_describe_ruc_package(arguments: dict[str, Any]) -> dict[str, Any]:
    options = resolve_call_options(arguments, default_target="arsim")
    target = options["target"]
    data = run_plc_toolchain(
        "DescribePackage",
        target=target,
        project_path=options["project_path"],
        config=options["config"],
        targets_path=options["targets_path"],
        toolchain=options["toolchain"],
        toolchains_path=options["toolchains_path"],
        package_path=arguments.get("package_path"),
        timeout_seconds=int(arguments.get("timeout_seconds") or 30),
    )
    return wrap_result("plc_describe_ruc_package", "DescribePackage", data, target)


def plc_download_ruc(arguments: dict[str, Any]) -> dict[str, Any]:
    from br_plc_toolchain.services.runtime_pvi import validate_target_name

    started = download.RECEIVED_AT.get() or time.monotonic()
    options = resolve_call_options(arguments, default_target="arsim", require_explicit_target=True)
    target = validate_target_name(options["target"])
    project, _ = load_project_config(options["project_path"], REPO_ROOT)
    timeout = download.download_timeout(project, arguments.get("timeout_seconds"))
    operation_id = _CURRENT_OPERATION_ID.get() or uuid.uuid4().hex
    download_recovery.bind(operation_id, timeout, started + timeout)
    data = run_plc_toolchain(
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
        force_arsim_download=arguments.get("force_arsim_download") is True,
        bypass_download_safety=arguments.get("bypass_download_safety") is True,
        timeout_seconds=timeout,
        download_deadline=started + timeout,
        operation_id=operation_id,
    )
    data["effective_timeout_seconds"] = timeout
    return wrap_result("plc_download_ruc", "Download", data, target)


def plc_verify_opcua(arguments: dict[str, Any]) -> dict[str, Any]:
    options = resolve_call_options(arguments, default_target="arsim")
    target = options["target"]
    opcua_node_ids = arguments.get("opcua_node_ids")
    if opcua_node_ids is not None and not isinstance(opcua_node_ids, list):
        raise ValueError("opcua_node_ids must be an array of strings.")
    data = run_plc_toolchain(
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
    return wrap_result("plc_verify_opcua", "VerifyOpcUa", data, target)


def plc_run_arsim_closed_loop(arguments: dict[str, Any]) -> dict[str, Any]:
    options = resolve_call_options(
        arguments, default_target="arsim", require_explicit_target=True
    )
    target = options["target"]
    execute = arguments.get("execute") is True
    data = run_plc_toolchain(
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
    return wrap_result("plc_run_arsim_closed_loop", "RunArsimClosedLoop", data, target)


def plc_run_verification_suite(arguments: dict[str, Any]) -> dict[str, Any]:
    options = resolve_call_options(arguments, default_target="arsim")
    target = options["target"]
    data = run_plc_toolchain(
        "RunVerificationSuite",
        target=target,
        project_path=options["project_path"],
        config=options["config"],
        targets_path=options["targets_path"],
        toolchain=options["toolchain"],
        toolchains_path=options["toolchains_path"],
        timeout_seconds=int(arguments.get("timeout_seconds") or 120),
    )
    return wrap_result("plc_run_verification_suite", "RunVerificationSuite", data, target)


def plc_run_io_test_case(arguments: dict[str, Any]) -> dict[str, Any]:
    options = resolve_call_options(
        arguments, default_target="arsim", require_explicit_target=True
    )
    target = options["target"]
    case_name = arguments.get("case_name")
    if not case_name:
        raise ValueError("case_name is required.")
    execute = arguments.get("execute") is True
    data = run_plc_toolchain(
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
    return wrap_result("plc_run_io_test_case", "RunIoTestCase", data, target)


def plc_run_test_suite(arguments: dict[str, Any]) -> dict[str, Any]:
    options = resolve_call_options(
        arguments, default_target="arsim", require_explicit_target=True
    )
    target = options["target"]
    execute = arguments.get("execute") is True
    data = run_plc_toolchain(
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
    return wrap_result("plc_run_test_suite", "RunTestSuite", data, target)


def plc_reset_test_harness(arguments: dict[str, Any]) -> dict[str, Any]:
    options = resolve_call_options(
        arguments, default_target="arsim", require_explicit_target=True
    )
    target = options["target"]
    execute = arguments.get("execute") is True
    data = run_plc_toolchain(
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
    return wrap_result("plc_reset_test_harness", "ResetTestHarness", data, target)


def plc_get_target_config(arguments: dict[str, Any]) -> dict[str, Any]:
    options = resolve_call_options(arguments, default_target="arsim")
    target = options["target"]
    data = run_plc_toolchain(
        "GetTargetConfig",
        target=target,
        project_path=options["project_path"],
        config=options["config"],
        targets_path=options["targets_path"],
        toolchain=options["toolchain"],
        toolchains_path=options["toolchains_path"],
        timeout_seconds=int(arguments.get("timeout_seconds") or 30),
    )
    return wrap_result("plc_get_target_config", "GetTargetConfig", data, target)


def plc_list_targets(arguments: dict[str, Any]) -> dict[str, Any]:
    options = resolve_call_options(arguments, default_target="arsim")
    target = options["target"]
    data = run_plc_toolchain(
        "ListTargets",
        target=target,
        project_path=options["project_path"],
        config=options["config"],
        targets_path=options["targets_path"],
        toolchain=options["toolchain"],
        toolchains_path=options["toolchains_path"],
        timeout_seconds=int(arguments.get("timeout_seconds") or 30),
    )
    return wrap_result("plc_list_targets", "ListTargets", data, target)


def plc_list_environments(arguments: dict[str, Any]) -> dict[str, Any]:
    data = {"command": "ListEnvironments", "ok": False,
            "error": "Named environments are no longer supported; use project_path and target."}
    return wrap_result("plc_list_environments", "ListEnvironments", data, "")


def _resolve_toolchain_arguments(arguments: dict[str, Any]):
    from br_plc_toolchain.config import resolve_toolchain

    options = resolve_call_options(arguments)
    registry_path = options["toolchains_path"]
    return resolve_toolchain(options["toolchain"] or None, registry_path=registry_path)


def plc_list_toolchains(arguments: dict[str, Any]) -> dict[str, Any]:
    from br_plc_toolchain.config import list_toolchains

    options = resolve_call_options(arguments)
    data = list_toolchains(registry_path=options["toolchains_path"])
    return wrap_result("plc_list_toolchains", "ListToolchains", data, "")


def plc_get_toolchain(arguments: dict[str, Any]) -> dict[str, Any]:
    resolved = _resolve_toolchain_arguments(arguments)
    data = {"ok": True, "toolchain": resolved.to_dict()}
    return wrap_result("plc_get_toolchain", "GetToolchain", data, "")


def diagnostic_options(arguments: dict[str, Any]) -> dict[str, str]:
    options = resolve_call_options(arguments, default_target="arsim")
    options["environment"] = str(arguments.get("environment") or "")
    return options


def plc_doctor(arguments: dict[str, Any]) -> dict[str, Any]:
    options = diagnostic_options(arguments)
    data = run_doctor(options)
    return wrap_result("plc_doctor", "Doctor", data, options["target"])


def plc_validate_environment(arguments: dict[str, Any]) -> dict[str, Any]:
    options = diagnostic_options(arguments)
    data = validate_environment(options)
    return wrap_result(
        "plc_validate_environment", "ValidateEnvironment", data, options["target"]
    )


def plc_list_reports(arguments: dict[str, Any]) -> dict[str, Any]:
    data = diagnostic_list_reports(
        limit=int(arguments.get("limit") or 20),
        kind=str(arguments.get("kind") or "all"),
        status=str(arguments.get("status") or "all"),
    )
    return wrap_result("plc_list_reports", "ListReports", data, "")


def plc_read_report_summary(arguments: dict[str, Any]) -> dict[str, Any]:
    report_path = str(arguments.get("report_path") or "").strip()
    if not report_path:
        raise ValueError("report_path is required.")
    data = diagnostic_read_report_summary(report_path)
    return wrap_result("plc_read_report_summary", "ReadReportSummary", data, "")


def run_symbol_index(arguments: dict[str, Any], *, search: bool) -> dict[str, Any]:
    options = resolve_call_options(arguments, default_target="arsim")
    script = REPO_ROOT / "tools" / "plc_symbol_index.py"
    project_file = Path(options["project_path"])
    if not project_file.is_absolute():
        project_file = REPO_ROOT / project_file
    config_file = options["project_config_path"]
    catalog_dir = Path(config_file).parent if config_file else project_file.parent
    catalog_path = catalog_dir / ".br-auto-dev" / "plc_symbol_catalog.json"
    args = [
        "python",
        str(script),
        "--targets-file",
        options["targets_path"],
        "--project-root",
        str(project_file.parent),
        "--output-file",
        str(catalog_path),
        "--offset",
        str(max(0, int(arguments.get("offset") or 0))),
        "--limit",
        str(max(1, min(500, int(arguments.get("limit") or 200)))),
    ]
    query = arguments.get("query")
    module = arguments.get("module")
    access = arguments.get("access")
    if search and query:
        args.extend(["--query", str(query)])
    if search and module:
        args.extend(["--module", str(module)])
    if search and access:
        args.extend(["--access", str(access)])

    completed = subprocess.run(
        args,
        cwd=REPO_ROOT,
        stdin=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        timeout=int(arguments.get("timeout_seconds") or 30),
        check=False,
    )
    stdout = (completed.stdout or "").strip()
    stderr = (completed.stderr or "").strip()
    if not stdout:
        raise ToolchainError(
            "PLC symbol index returned no JSON output.",
            stdout=stdout,
            stderr=stderr,
            exit_code=completed.returncode,
        )
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise ToolchainError(
            f"PLC symbol index returned invalid JSON: {exc}",
            stdout=stdout,
            stderr=stderr,
            exit_code=completed.returncode,
        ) from exc
    if stderr:
        data.setdefault("stderr", stderr)
    data.setdefault("process_exit_code", completed.returncode)
    if data.get("ok") and _CATALOG_WATCHER is not None:
        targets_file = Path(options["targets_path"])
        if not targets_file.is_absolute():
            targets_file = REPO_ROOT / targets_file
        try:
            _CATALOG_WATCHER.register(targets_file.resolve(), project_file.parent.resolve(), catalog_path.resolve())
        except (OSError, ValueError, KeyError, TypeError) as exc:
            data.setdefault("warnings", []).append(f"Automatic catalog refresh could not start: {exc}")
    return data


def plc_list_variables(arguments: dict[str, Any]) -> dict[str, Any]:
    data = run_symbol_index(arguments, search=False)
    options = resolve_call_options(arguments, default_target="arsim")
    return wrap_result("plc_list_variables", "ListVariables", data, options["target"])


def plc_search_variables(arguments: dict[str, Any]) -> dict[str, Any]:
    data = run_symbol_index(arguments, search=True)
    options = resolve_call_options(arguments, default_target="arsim")
    return wrap_result("plc_search_variables", "SearchVariables", data, options["target"])


def _ensure_runtime_target(arguments: dict[str, Any]) -> tuple[Any, str]:
    service = runtime_pvi_service()
    environment = load_environment(arguments.get("environment"))
    project, project_path = load_project_config(str(arguments.get("project_path") or ""), REPO_ROOT)
    target = str(arguments.get("target") or project.get("target") or environment.get("target") or "").strip()
    ip = arguments.get("ip") or environment.get("ip")
    declared_role = arguments.get("declared_role") or environment.get("declared_role")
    if project_path:
        target_config = (project.get("targets") or {}).get(target)
        if not isinstance(target_config, dict):
            raise ValueError(f"Target '{target}' is not configured in the project")
        if ip and str(ip) != target_config["ip"]:
            raise ValueError("Runtime IP does not match the project target")
        if declared_role and declared_role != target_config["role"]:
            raise ValueError("Runtime role does not match the project target")
        ip, declared_role = target_config["ip"], target_config["role"]
    selected_toolchain_id = str(arguments.get("toolchain") or project.get("toolchain") or environment.get("toolchain") or "")
    if ip:
        from br_plc_toolchain.config import resolve_toolchain

        selected_toolchain = resolve_toolchain(
            selected_toolchain_id or None,
            registry_path=arguments.get("toolchains_path")
            or environment.get("toolchains_path")
            or DEFAULT_TOOLCHAINS_PATH,
        )
        registration = service.register_ephemeral_target(
            ip=str(ip),
            name=target or None,
            declared_role=declared_role,
            **({"project_config": project} if project_path else {}),
            pvi_dll_path=(
                str(selected_toolchain.pvi_dll_dir)
                if selected_toolchain.pvi_dll_dir
                else None
            ),
        )
        target = registration["target"]["name"]
    if not target:
        raise ValueError("target is required after initial runtime discovery")
    return service, target


def _runtime_ref(arguments: dict[str, Any]):
    from br_plc_toolchain.backends.pvi import VariableRef

    return VariableRef(
        name=str(arguments.get("name") or ""),
        scope=str(arguments.get("scope") or "task"),
        task=arguments.get("task"),
    )


def plc_discover_runtime_target(arguments: dict[str, Any]) -> dict[str, Any]:
    service, target = _ensure_runtime_target(arguments)
    return service.discover_target(target)


def plc_runtime_health(arguments: dict[str, Any]) -> dict[str, Any]:
    service, target = _ensure_runtime_target(arguments)
    result = service.health(target)
    from version import SERVER_RUNTIME

    result["server_runtime"] = dict(SERVER_RUNTIME)
    return result


def plc_save_runtime_target(arguments: dict[str, Any]) -> dict[str, Any]:
    service, target = _ensure_runtime_target(arguments)
    return service.save_target(
        target,
        filename=str(arguments.get("filename") or ""),
        execute=arguments.get("execute") is True,
        overwrite=arguments.get("overwrite") is True,
    )


def plc_list_runtime_tasks(arguments: dict[str, Any]) -> dict[str, Any]:
    service, target = _ensure_runtime_target(arguments)
    return service.list_tasks(target)


def plc_list_runtime_variables(arguments: dict[str, Any]) -> dict[str, Any]:
    service, target = _ensure_runtime_target(arguments)
    return service.list_variables(
        target,
        scope=str(arguments.get("scope") or "task"),
        task=arguments.get("task"),
        pattern=str(arguments.get("pattern") or "*"),
        limit=int(arguments.get("limit") or 200),
        offset=int(arguments.get("offset") or 0),
        refresh=arguments.get("refresh") is True,
    )


def plc_get_runtime_variable_info(arguments: dict[str, Any]) -> dict[str, Any]:
    service, target = _ensure_runtime_target(arguments)
    return service.variable_info(
        target,
        _runtime_ref(arguments),
        expand=arguments.get("expand") is True,
        max_depth=int(arguments.get("max_depth") or 3),
        max_fields=int(arguments.get("max_fields") or 128),
    )


def plc_read_runtime_variable(arguments: dict[str, Any]) -> dict[str, Any]:
    service, target = _ensure_runtime_target(arguments)
    return service.read(target, _runtime_ref(arguments))


def plc_start_pvi_trace(arguments: dict[str, Any]) -> dict[str, Any]:
    refs = _parse_variable_specs(arguments.get("variables"), limit=128)
    service, target = _ensure_runtime_target(arguments)
    del service  # TraceManager owns the service reference and its worker lifecycle.
    return pvi_trace_manager().start(
        target,
        refs,
        duration_seconds=int(arguments.get("duration_seconds") or 30),
        interval_ms=int(arguments.get("interval_ms") or 500),
    )


def plc_get_pvi_trace_status(arguments: dict[str, Any]) -> dict[str, Any]:
    return pvi_trace_manager().status(str(arguments.get("trace_id") or ""))


def plc_read_pvi_trace(arguments: dict[str, Any]) -> dict[str, Any]:
    return pvi_trace_manager().read(
        str(arguments.get("trace_id") or ""),
        from_ms=int(arguments.get("from_ms") or 0),
        to_ms=(int(arguments["to_ms"]) if arguments.get("to_ms") is not None else None),
        max_samples=int(arguments.get("max_samples") or 1000),
        downsample=int(arguments.get("downsample") or 1),
    )


def plc_stop_pvi_trace(arguments: dict[str, Any]) -> dict[str, Any]:
    return pvi_trace_manager().stop(str(arguments.get("trace_id") or ""))


def plc_open_test_session(arguments: dict[str, Any]) -> dict[str, Any]:
    service, target = _ensure_runtime_target(arguments)
    return service.open_test_session(
        target,
        execute=arguments.get("execute") is True,
        ttl_minutes=int(arguments.get("ttl_minutes") or 60),
    )


def plc_close_test_session(arguments: dict[str, Any]) -> dict[str, Any]:
    return runtime_pvi_service().close_test_session(str(arguments.get("session_id") or ""))


def plc_write_runtime_variable(arguments: dict[str, Any]) -> dict[str, Any]:
    service, target = _ensure_runtime_target(arguments)
    return service.write(
        target,
        _runtime_ref(arguments),
        arguments.get("value"),
        execute=arguments.get("execute") is True,
        session_id=arguments.get("session_id"),
    )


def plc_write_pvi_batch(arguments: dict[str, Any]) -> dict[str, Any]:
    from br_plc_toolchain.backends.pvi import parse_variable_ref

    raw_writes = arguments.get("writes")
    if not isinstance(raw_writes, list) or not raw_writes:
        raise ValueError("writes must be a non-empty array of {variable, value} objects")
    pairs = [
        (parse_variable_ref(str(item["variable"])), item["value"])
        for item in raw_writes
    ]
    service, target = _ensure_runtime_target(arguments)
    readback_wait_ms = (
        int(arguments["readback_wait_ms"])
        if arguments.get("readback_wait_ms") is not None
        else 50
    )
    return service.write_many(
        target,
        pairs,
        execute=arguments.get("execute") is True,
        stop_on_error=True,
        readback_wait_ms=readback_wait_ms,
        session_id=arguments.get("session_id"),
    )


def plc_control_runtime(arguments: dict[str, Any]) -> dict[str, Any]:
    from br_plc_toolchain.config import resolve_toolchain

    service, target = _ensure_runtime_target(arguments)
    action = str(arguments.get("action") or "").strip().lower()
    if action not in {"warmstart", "coldstart"}:
        raise ValueError("action must be 'warmstart' or 'coldstart'")
    pvi_transfer_exe: str | None = None
    try:
        options = resolve_call_options(arguments)
        chain = resolve_toolchain(
            options["toolchain"] or None,
            registry_path=options["toolchains_path"] or None,
        )
        pvi_transfer_exe = str(chain.pvi_transfer_exe)
    except Exception:
        pvi_transfer_exe = None
    return service.restart_target(
        target,
        mode=action,
        execute=arguments.get("execute") is True,
        timeout_seconds=float(arguments.get("timeout_seconds") or 30),
        pvi_transfer_exe=pvi_transfer_exe,
    )


def plc_check_arsim_occupancy(arguments: dict[str, Any]) -> dict[str, Any]:
    import ipaddress

    addresses = arguments.get("addresses") or [f"127.0.0.{i}" for i in range(1, 6)]
    if any(not ipaddress.ip_address(item).is_loopback or ipaddress.ip_address(item).version != 4 for item in addresses):
        raise ValueError("ARsim addresses must be IPv4 loopback addresses")
    command = [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(REPO_ROOT / "tools" / "arsim_occupancy.ps1"),
        "-Addresses",
        ",".join(addresses),
    ]
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=int(arguments.get("timeout_seconds") or 30),
        check=False,
    )
    stdout = (result.stdout or "").strip()
    stderr = (result.stderr or "").strip()
    if result.returncode != 0:
        combined = f"{stderr}\n{stdout}"
        is_policy = any(
            token in combined
            for token in ("Execution_Policies", "UnauthorizedAccess", "PSSecurityException", "running scripts is disabled")
        )
        raise ToolchainError(
            f"ARsim occupancy script failed with exit code {result.returncode}.",
            stdout=stdout[-2048:],
            stderr=stderr[-2048:],
            exit_code=result.returncode,
            error_code="POWERSHELL_EXECUTION_POLICY_BLOCKED" if is_policy else "OCCUPANCY_FAILED",
            stage="occupancy",
            command="CheckArsimOccupancy",
            details={
                "exit_code": result.returncode,
                "stderr": stderr[-2048:],
                "stdout": stdout[-2048:],
            },
            remediation=[
                "PowerShell script execution was blocked; verify ExecutionPolicy Bypass is allowed by group policy."
                if is_policy
                else "Inspect details.stderr from tools/arsim_occupancy.ps1 before retrying."
            ],
        )
    try:
        return json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise ToolchainError(
            f"ARsim occupancy script returned invalid JSON: {exc}",
            stdout=stdout[-2048:],
            stderr=stderr[-2048:],
            exit_code=result.returncode,
            error_code="OCCUPANCY_FAILED",
            stage="occupancy",
            command="CheckArsimOccupancy",
            details={"exit_code": result.returncode, "stderr": stderr[-2048:], "stdout": stdout[-2048:]},
        ) from exc


def plc_provision_arsim(arguments: dict[str, Any]) -> dict[str, Any]:
    from br_plc_toolchain.config import resolve_toolchain
    from arsim_provision import provision

    options = resolve_call_options(arguments, require_explicit_target=True)
    if arguments.get("execute") is not True:
        raise PermissionError("ARsim provisioning requires execute=true")
    readiness = str(arguments.get("readiness") or "listening")
    ensure_run = arguments.get("ensure_run") is True
    if readiness not in {"listening", "runtime", "run"}:
        raise ValueError("readiness must be one of: listening, runtime, run")
    effective_readiness = "run" if (ensure_run and readiness == "listening") else readiness

    target_config = json.loads(Path(options["targets_path"]).read_text(encoding="utf-8-sig"))["targets"][options["target"]]
    if target_config.get("role") != "arsim" or target_config.get("allow_auto_download", True) is not True:
        raise PermissionError("ARsim provisioning requires an ARsim target with download enabled")
    package = run_plc_toolchain("DescribePackage", target=options["target"], project_path=options["project_path"], config=options["config"], targets_path=options["targets_path"], toolchain=options["toolchain"], toolchains_path=options["toolchains_path"], timeout_seconds=30)
    if not package.get("ok") or package.get("cpu_type") != "AR000" or package.get("runtime_type") != "AR Simulation":
        raise ValueError("Project RUC is not a confirmed ARsim package")
    chain = resolve_toolchain(options["toolchain"] or None, registry_path=options["toolchains_path"] or None)
    total_timeout = int(arguments.get("timeout_seconds") or 180)
    overall_deadline = time.monotonic() + total_timeout
    result = provision(
        options,
        target_config,
        package,
        chain,
        plc_check_arsim_occupancy,
        total_timeout,
        replace_existing=arguments.get("replace_existing") is True,
    )
    if not result.get("ok"):
        return result

    result["readiness_requested"] = effective_readiness
    result["auto_warmstarted"] = False
    readiness_started = time.monotonic()
    cpu_status: Any = None
    run_state: str | None = None

    if effective_readiness in {"runtime", "run"}:
        health = _query_arsim_health(arguments, options, result.get("ip"))
        if health and health.get("ok"):
            cpu_status = health.get("cpu_status")
            run_state = _normalize_run_state(cpu_status)
        if run_state is None:
            remaining = max(15, int(overall_deadline - time.monotonic()))
            probe = run_plc_toolchain(
                "Probe",
                target=options["target"],
                project_path=options["project_path"],
                config=options["config"],
                targets_path=options["targets_path"],
                toolchain=options["toolchain"],
                toolchains_path=options["toolchains_path"],
                timeout_seconds=min(remaining, 45),
            )
            result["probe"] = probe
            if not probe.get("ok"):
                result["ok"] = False
                result["stage"] = "readiness"
                result["error_code"] = "TARGET_PROBE_INVALID"
                result["error"] = "ARsim port 11169 is listening but runtime probe did not succeed."
                if isinstance(result.get("stage_timings"), dict):
                    result["stage_timings"]["readiness_s"] = round(time.monotonic() - readiness_started, 3)
                return result
            cpu_status = probe.get("plc_status")
            run_state = _normalize_run_state(cpu_status)
        result["cpu_status"] = cpu_status
        result["run_state"] = run_state
        if effective_readiness == "run":
            if run_state != "RUN":
                remaining = max(15.0, overall_deadline - time.monotonic())
                try:
                    ws = _warmstart_arsim_to_run(
                        arguments,
                        options,
                        target_ip=result.get("ip"),
                        timeout_seconds=min(remaining, 60.0),
                        pvi_transfer_exe=str(chain.pvi_transfer_exe),
                    )
                    result["auto_warmstarted"] = True
                    result["warmstart"] = ws.get("restart")
                    if ws.get("cpu_status"):
                        result["cpu_status"] = ws["cpu_status"]
                    if ws.get("run_state"):
                        result["run_state"] = ws["run_state"]
                except Exception as exc:
                    result["warmstart_error"] = str(exc)
            if result.get("run_state") == "RUN":
                result["stage"] = "runtime_running"
            else:
                result["ok"] = False
                result["stage"] = "readiness"
                result["error_code"] = "ARSIM_NOT_IN_RUN"
                result["error"] = (
                    f"ARsim started in {result.get('run_state') or 'unknown'} mode instead of RUN."
                )
        else:
            result["stage"] = "runtime_reachable"
    else:
        health = _query_arsim_health(arguments, options, result.get("ip"))
        if health and health.get("ok"):
            result["cpu_status"] = health.get("cpu_status")
            result["run_state"] = _normalize_run_state(health.get("cpu_status"))

    if isinstance(result.get("stage_timings"), dict):
        result["stage_timings"]["readiness_s"] = round(time.monotonic() - readiness_started, 3)
    return result


def plc_manage_arsim(arguments: dict[str, Any]) -> dict[str, Any]:
    import arsim_registry

    action = str(arguments.get("action") or "").strip().lower()
    if action not in {"list", "stop", "restart", "clean"}:
        raise ValueError("action must be one of: list, stop, restart, clean")

    project_path = arguments.get("project_path")
    if isinstance(project_path, str) and project_path.strip():
        candidate = Path(project_path)
        if not candidate.is_absolute():
            candidate = REPO_ROOT / candidate
        project_path = str(candidate.resolve())
    else:
        project_path = None

    target = str(arguments["target"]).strip() if arguments.get("target") else None
    run_id = str(arguments["run_id"]).strip() if arguments.get("run_id") else None
    execute = arguments.get("execute") is True
    timeout_seconds = int(arguments.get("timeout_seconds") or 30)

    if action == "list":
        return arsim_registry.list_arsim_instances(
            project_path=project_path,
            target=target,
            run_id=run_id,
        )
    if action == "stop":
        return arsim_registry.stop_arsim_instance(
            project_path=project_path,
            target=target,
            run_id=run_id,
            execute=execute,
            occupancy=plc_check_arsim_occupancy,
            timeout_seconds=timeout_seconds,
        )
    if action == "restart":
        return arsim_registry.restart_arsim_instance(
            project_path=project_path,
            target=target,
            run_id=run_id,
            execute=execute,
            occupancy=plc_check_arsim_occupancy,
            timeout_seconds=timeout_seconds,
        )
    keep_latest = int(arguments.get("keep_latest") if arguments.get("keep_latest") is not None else 2)
    return arsim_registry.clean_arsim_directories(
        project_path=project_path,
        target=target,
        run_id=run_id,
        keep_latest=keep_latest,
        execute=execute,
    )


def plc_inspect_project(arguments: dict[str, Any]) -> dict[str, Any]:
    from br_plc_toolchain.project import inspect_project

    return inspect_project(
        project_path=str(arguments.get("project_path") or ""),
        config=str(arguments["config"]).strip() if arguments.get("config") else None,
        include_files=arguments.get("include_files") is True,
        check_integrity=(
            arguments.get("check_integrity") is not False
        ),
        repo_root=REPO_ROOT,
    )


def plc_init_project_config(arguments: dict[str, Any]) -> dict[str, Any]:
    import project_init

    return project_init.init_project_config(
        project_path=str(arguments.get("project_path") or ""),
        template=str(arguments.get("template") or "arsim"),
        config=str(arguments["config"]).strip() if arguments.get("config") else None,
        ip=str(arguments["ip"]).strip() if arguments.get("ip") else None,
        target=str(arguments["target"]).strip() if arguments.get("target") else None,
        toolchain=str(arguments["toolchain"]).strip() if arguments.get("toolchain") else None,
        toolchains_path=arguments.get("toolchains_path"),
        overwrite=arguments.get("overwrite") is True,
        execute=arguments.get("execute") is True,
        repo_root=REPO_ROOT,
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
