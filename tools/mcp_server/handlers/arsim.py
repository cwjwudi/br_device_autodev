"""MCP tool handlers for arsim."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import toolchain as tc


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
        service, runtime_target = tc._ensure_runtime_target(runtime_args)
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
    service, runtime_target = tc._ensure_runtime_target(runtime_args)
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
    options = tc.resolve_call_options(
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
        return tc.wrap_result("plc_start_arsim", "StartArsim", data, target)
    timeout_seconds = int(arguments.get("timeout_seconds") or 30)
    data = tc.run_plc_toolchain(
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
        probe = tc.run_plc_toolchain(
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
                        ws = tc._warmstart_arsim_to_run(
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
                application_readiness = tc.run_plc_toolchain(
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
    return tc.wrap_result("plc_start_arsim", "StartArsim", data, target)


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
        str(tc.REPO_ROOT / "tools" / "arsim_occupancy.ps1"),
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
        raise tc.ToolchainError(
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
        raise tc.ToolchainError(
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

    options = tc.resolve_call_options(arguments, require_explicit_target=True)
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
    package = tc.run_plc_toolchain("DescribePackage", target=options["target"], project_path=options["project_path"], config=options["config"], targets_path=options["targets_path"], toolchain=options["toolchain"], toolchains_path=options["toolchains_path"], timeout_seconds=30)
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
            probe = tc.run_plc_toolchain(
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
            candidate = tc.REPO_ROOT / candidate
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
