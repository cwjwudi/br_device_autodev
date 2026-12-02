from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from locks import resolve_scope_context
from version import SERVER_RUNTIME


REPO_ROOT = Path(__file__).resolve().parents[2]
AUDIT_DIR = REPO_ROOT / "var" / "audit"
SENSITIVE_KEY_PARTS = ("password", "secret", "token", "credential")
AUDIT_RETENTION_DAYS = 30
AUDIT_MAX_BYTES = 100 * 1024 * 1024
TRUSTED_PVI_ROLES = {"arsim"}
PVI_ACCESS_TOOLS = {
    "plc_read_pvi",
    "plc_read_pvi_batch",
    "plc_write_pvi",
    "plc_discover_runtime_target",
    "plc_list_runtime_tasks",
    "plc_list_runtime_variables",
    "plc_get_runtime_variable_info",
    "plc_read_runtime_variable",
    "plc_write_runtime_variable",
    "plc_write_pvi_batch",
    "plc_control_runtime",
    "plc_start_pvi_trace",
    "plc_get_pvi_trace_status",
    "plc_read_pvi_trace",
    "plc_stop_pvi_trace",
    "plc_run_io_test_case",
    "plc_run_test_suite",
    "plc_reset_test_harness",
}


def _safe_value(key: str, value: Any) -> Any:
    lowered = key.lower()
    if any(part in lowered for part in SENSITIVE_KEY_PARTS):
        return "<redacted>"
    if key == "writes" and isinstance(value, list):
        variables = [
            str(item.get("variable"))
            for item in value
            if isinstance(item, dict) and item.get("variable")
        ]
        return {"count": len(value), "variables": variables}
    if key == "value":
        return "<redacted>"
    if isinstance(value, dict):
        return {str(name): _safe_value(str(name), item) for name, item in value.items()}
    if isinstance(value, list):
        return [_safe_value(key, item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def summarize_request(arguments: dict[str, Any]) -> dict[str, Any]:
    return {str(key): _safe_value(str(key), value) for key, value in arguments.items()}


def summarize_result(result: dict[str, Any] | None) -> dict[str, Any] | None:
    if result is None:
        return None
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    report_path = data.get("report_path") or result.get("report_path")
    summary = {
        "ok": bool(result.get("ok")),
        "summary": result.get("summary"),
        "target": result.get("target"),
        "report_path": report_path,
        "logs": [str(item) for item in (result.get("logs") or [])],
        "warnings": [str(item) for item in (result.get("warnings") or [])],
    }
    writes = data.get("writes") or result.get("writes")
    if isinstance(writes, list):
        summary["writes"] = [
            {
                "variable": item.get("variable") or item.get("name"),
                "ok": bool(item.get("ok")),
                "before": item.get("before"),
                "requested": item.get("requested_value", item.get("requested")),
                "readback": item.get("readback"),
                "warning": item.get("warning"),
                "error": item.get("error"),
            }
            for item in writes
            if isinstance(item, dict)
        ]
    for name in (
        "download_ok",
        "download_state",
        "effective_timeout_seconds",
        "safety_bypassed",
        "deployment_state",
        "stage",
        "error_code",
        "build_command",
        "parsed_security_risks",
        "ruc_fallback_used",
        "cpu_status",
        "run_state",
        "auto_warmstarted",
    ):
        value = data.get(name, result.get(name))
        if value is not None:
            summary[name] = value
    return summary


def pvi_access_mode(tool: str, target_role: Any) -> str | None:
    if tool not in PVI_ACCESS_TOOLS:
        return None
    role = str(target_role or "unknown").lower()
    if role in TRUSTED_PVI_ROLES:
        return "trusted_role_unrestricted"
    if role == "production":
        return "production_conservative"
    return "restricted_or_unknown_role"


def prune_audit(directory: Path = AUDIT_DIR) -> None:
    """Keep generated audit state bounded without touching non-audit files."""
    if not directory.exists():
        return
    now = datetime.now(timezone.utc).timestamp()
    files = [path for path in directory.glob("*/*.json") if path.is_file()]
    total_bytes = sum(path.stat().st_size for path in files)
    cutoff = now - AUDIT_RETENTION_DAYS * 86400
    for path in sorted(files, key=lambda item: item.stat().st_mtime):
        remove = path.stat().st_mtime < cutoff or total_bytes > AUDIT_MAX_BYTES
        if not remove:
            continue
        size = path.stat().st_size
        path.unlink(missing_ok=True)
        total_bytes = max(0, total_bytes - size)
    for day_dir in directory.iterdir():
        if day_dir.is_dir() and not any(day_dir.iterdir()):
            day_dir.rmdir()


def _should_mirror_project_logs(project_path: str | None) -> Path | None:
    if not project_path:
        return None
    candidate = Path(project_path)
    project_dir = candidate.parent if candidate.suffix.lower() == ".apj" else candidate
    if not project_dir.is_dir():
        return None
    env_flag = os.environ.get("BR_PLC_MIRROR_PROJECT_LOGS", "").strip().lower()
    if env_flag in {"1", "true", "yes"}:
        return project_dir
    cfg_path = project_dir / "br-auto-dev.json"
    if cfg_path.is_file():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
            if isinstance(cfg, dict) and cfg.get("mirror_logs") is True:
                return project_dir
        except (OSError, json.JSONDecodeError):
            pass
    return None


def write_audit_event(
    *,
    tool: str,
    status: str,
    arguments: dict[str, Any],
    operation_id: str,
    lock_keys: list[str],
    result: dict[str, Any] | None = None,
    error: str | None = None,
    directory: Path = AUDIT_DIR,
) -> str:
    now = datetime.now(timezone.utc)
    try:
        context = resolve_scope_context(arguments)
    except (ValueError, OSError):
        context = {
            "environment": arguments.get("environment"),
            "target": arguments.get("target"),
            "project_path": arguments.get("project_path"),
            "config": arguments.get("config"),
            "targets_path": arguments.get("targets_path"),
            "target_role": None,
            "target_ip": arguments.get("ip"),
        }
    payload = {
        "schema_version": 2,
        "event_id": uuid.uuid4().hex,
        "operation_id": operation_id,
        "timestamp": now.isoformat(),
        "tool": tool,
        "status": status,
        "target": context["target"],
        "target_role": context["target_role"],
        "environment": context["environment"],
        "project_path": context["project_path"],
        "config": context["config"],
        "targets_path": context["targets_path"],
        "lock_keys": lock_keys,
        "request_summary": summarize_request(arguments),
        "result_summary": summarize_result(result),
        "error": error,
        "process_id": os.getpid(),
        "server_runtime": dict(SERVER_RUNTIME),
    }
    access_mode = pvi_access_mode(tool, context["target_role"])
    if access_mode is not None:
        payload["pvi_access_mode"] = access_mode
    day_str = now.strftime("%Y-%m-%d")
    day_dir = directory / day_str
    day_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{now.strftime('%H%M%S_%f')}_{tool}_{status}_{payload['event_id'][:8]}.json"
    path = day_dir / filename
    serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    temporary = path.with_suffix(path.suffix + f".{uuid.uuid4().hex}.tmp")
    temporary.write_text(serialized, encoding="utf-8")
    temporary.replace(path)

    mirror_root = _should_mirror_project_logs(context.get("project_path"))
    if mirror_root is not None:
        try:
            mirror_dir = mirror_root / ".br-auto-dev" / "logs" / "audit" / day_str
            mirror_dir.mkdir(parents=True, exist_ok=True)
            (mirror_dir / filename).write_text(serialized, encoding="utf-8")
        except OSError:
            pass

    prune_audit(directory)
    return str(path)


def find_audit_events(
    attempt_id: str,
    *,
    directory: Path = AUDIT_DIR,
) -> dict[str, Any]:
    needle = attempt_id.strip()
    if not needle:
        raise ValueError("attempt_id is required.")
    events: list[dict[str, Any]] = []
    if directory.exists():
        files = sorted(
            (p for p in directory.glob("*/*.json") if p.is_file()),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
        for path in files:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(data, dict):
                continue
            op_id = str(data.get("operation_id") or "")
            ev_id = str(data.get("event_id") or "")
            if op_id == needle or ev_id == needle or op_id.startswith(needle) or ev_id.startswith(needle):
                events.append({"path": str(path), "event": data})
    events.sort(key=lambda item: str(item["event"].get("timestamp") or ""))
    return {
        "ok": bool(events),
        "attempt_id": needle,
        "count": len(events),
        "events": events,
        **({} if events else {"error_code": "AUDIT_NOT_FOUND", "error": f"No audit events found for attempt_id {needle!r}."}),
    }


def list_audit_events(
    *,
    limit: int = 20,
    directory: Path = AUDIT_DIR,
) -> dict[str, Any]:
    max_items = max(1, min(int(limit), 200))
    entries: list[dict[str, Any]] = []
    if directory.exists():
        files = sorted(
            (p for p in directory.glob("*/*.json") if p.is_file()),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
        for path in files[:max_items]:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(data, dict):
                continue
            entries.append(
                {
                    "path": str(path),
                    "timestamp": data.get("timestamp"),
                    "operation_id": data.get("operation_id"),
                    "event_id": data.get("event_id"),
                    "tool": data.get("tool"),
                    "status": data.get("status"),
                    "target": data.get("target"),
                    "error": data.get("error"),
                }
            )
    return {
        "ok": True,
        "count": len(entries),
        "directory": str(directory),
        "events": entries,
    }


def tail_logs(
    *,
    kind: str = "all",
    lines: int = 50,
    file_name: str | None = None,
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any]:
    max_lines = max(1, min(int(lines), 1000))
    var_dir = (repo_root / "var").resolve()
    candidates: list[tuple[str, Path]] = []

    if file_name:
        raw_path = Path(file_name)
        target = raw_path.resolve() if raw_path.is_absolute() else (var_dir / raw_path).resolve()
        try:
            target.relative_to(var_dir)
        except ValueError as exc:
            raise ValueError(f"Log file must stay within {var_dir}: {file_name}") from exc
        if not target.is_file():
            return {
                "ok": False,
                "error_code": "LOG_NOT_FOUND",
                "error": f"Log file not found: {target}",
                "kind": kind,
                "lines": max_lines,
                "sources": [],
            }
        candidates = [("custom", target)]
    else:
        daemon_log = var_dir / "daemon" / "daemon.log"
        error_log = var_dir / "reports" / "mcp_server_errors.log"
        build_logs_dir = var_dir / "logs"
        build_logs = sorted(
            [p for p in build_logs_dir.glob("build_*.log") if p.is_file()] if build_logs_dir.is_dir() else [],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        legacy_build_logs = sorted(
            [p for p in var_dir.glob("build_*.log") if p.is_file()] if var_dir.is_dir() else [],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        all_builds = sorted(build_logs + legacy_build_logs, key=lambda p: p.stat().st_mtime, reverse=True)

        if kind in {"all", "daemon"} and daemon_log.is_file():
            candidates.append(("daemon", daemon_log))
        if kind in {"all", "error"} and error_log.is_file():
            candidates.append(("error", error_log))
        if kind in {"all", "build"} and all_builds:
            candidates.append(("build", all_builds[0]))

    sources: list[dict[str, Any]] = []
    for source_kind, path in candidates:
        try:
            text_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as exc:
            sources.append({"kind": source_kind, "path": str(path), "error": str(exc), "lines": []})
            continue
        tail = text_lines[-max_lines:]
        sources.append(
            {
                "kind": source_kind,
                "path": str(path),
                "total_lines": len(text_lines),
                "returned_lines": len(tail),
                "lines": tail,
            }
        )

    return {
        "ok": True,
        "kind": kind,
        "lines_requested": max_lines,
        "count": len(sources),
        "sources": sources,
    }
