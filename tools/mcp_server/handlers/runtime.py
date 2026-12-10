"""MCP tool handlers for runtime."""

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


def plc_probe_target(arguments: dict[str, Any]) -> dict[str, Any]:
    options = tc.resolve_call_options(arguments, default_target="arsim")
    target = options["target"]
    data = tc.run_plc_toolchain(
        "Probe",
        target=target,
        project_path=options["project_path"],
        config=options["config"],
        targets_path=options["targets_path"],
        toolchain=options["toolchain"],
        toolchains_path=options["toolchains_path"],
        timeout_seconds=int(arguments.get("timeout_seconds") or 60),
    )
    return tc.wrap_result("plc_probe_target", "Probe", data, target)


def plc_read_pvi(arguments: dict[str, Any]) -> dict[str, Any]:
    """Compatibility wrapper for the legacy PVI CLI read shape."""
    options = tc.resolve_call_options(arguments, default_target="arsim")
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
        return tc.wrap_result("plc_read_pvi", "ReadPvi", data, target)
    data = tc.run_plc_toolchain(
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
    return tc.wrap_result("plc_read_pvi", "ReadPvi", data, target)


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
    options = tc.resolve_call_options(arguments, default_target="arsim")
    pvi_variables = arguments.get("variables")
    if pvi_variables is None:
        pvi_variables = arguments.get("pvi_variables")
    if not isinstance(pvi_variables, list) or not pvi_variables:
        raise ValueError("variables must be a non-empty array of strings for the legacy backend.")
    environment = tc.load_environment(arguments.get("environment"))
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
                str(tc.REPO_ROOT / "tools" / "pvi_read.py"),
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
                cwd=tc.REPO_ROOT,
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
                raise tc.ToolchainError(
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
        data = tc.run_plc_toolchain(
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
    options = tc.resolve_call_options(arguments, default_target="arsim")
    return _legacy_read_batch(
        {**arguments, "variables": variable_specs},
        target=options["target"],
    )


def plc_write_pvi(arguments: dict[str, Any]) -> dict[str, Any]:
    options = tc.resolve_call_options(
        arguments, default_target="arsim", require_explicit_target=True
    )
    target = options["target"]
    writes = arguments.get("writes")
    if not isinstance(writes, list) or not writes:
        raise ValueError("writes must be a non-empty array of {variable, value} objects.")
    writes_path = tc.write_json_argument_file(f"mcp_write_pvi_{target}", writes)
    execute = arguments.get("execute") is True
    data = tc.run_plc_toolchain(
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
    return tc.wrap_result("plc_write_pvi", "WritePvi", data, target)


def _ensure_runtime_target(arguments: dict[str, Any]) -> tuple[Any, str]:
    service = tc.runtime_pvi_service()
    environment = tc.load_environment(arguments.get("environment"))
    project, project_path = tc.load_project_config(str(arguments.get("project_path") or ""), tc.REPO_ROOT)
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
            or tc.DEFAULT_TOOLCHAINS_PATH,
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
            pvi_family=selected_toolchain.pvi_family,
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
    return tc.pvi_trace_manager().start(
        target,
        refs,
        duration_seconds=int(arguments.get("duration_seconds") or 30),
        interval_ms=int(arguments.get("interval_ms") or 500),
        sampling_mode=str(arguments.get("sampling_mode") or "auto"),
    )


def plc_get_pvi_trace_status(arguments: dict[str, Any]) -> dict[str, Any]:
    return tc.pvi_trace_manager().status(str(arguments.get("trace_id") or ""))


def plc_read_pvi_trace(arguments: dict[str, Any]) -> dict[str, Any]:
    return tc.pvi_trace_manager().read(
        str(arguments.get("trace_id") or ""),
        from_ms=int(arguments.get("from_ms") or 0),
        to_ms=(int(arguments["to_ms"]) if arguments.get("to_ms") is not None else None),
        max_samples=int(arguments.get("max_samples") or 1000),
        downsample=int(arguments.get("downsample") or 1),
    )


def plc_stop_pvi_trace(arguments: dict[str, Any]) -> dict[str, Any]:
    return tc.pvi_trace_manager().stop(str(arguments.get("trace_id") or ""))


def plc_open_test_session(arguments: dict[str, Any]) -> dict[str, Any]:
    service, target = _ensure_runtime_target(arguments)
    return service.open_test_session(
        target,
        execute=arguments.get("execute") is True,
        ttl_minutes=int(arguments.get("ttl_minutes") or 60),
    )


def plc_close_test_session(arguments: dict[str, Any]) -> dict[str, Any]:
    return tc.runtime_pvi_service().close_test_session(str(arguments.get("session_id") or ""))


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
        options = tc.resolve_call_options(arguments)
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
