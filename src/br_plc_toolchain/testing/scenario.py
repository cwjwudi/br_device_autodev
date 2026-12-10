"""Reusable scenario regression runner with trace, logger evidence, and auto-restore."""

from __future__ import annotations

import importlib.util
import json
import re
import time
import traceback
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from br_plc_toolchain.backends.pvi import VariableRef
from br_plc_toolchain.client import PviClient
from br_plc_toolchain.config import resolve_toolchain
from br_plc_toolchain.config.loader import REPO_ROOT
from br_plc_toolchain.policy.runtime import resolve_effective_pvi


def _safe_filename(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(name or "scenario").strip()).strip("_")
    return cleaned or "scenario"


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return repr(value)


def _normalize_restore_entry(entry: Any) -> tuple[str, Any]:
    if isinstance(entry, dict):
        if "value" not in entry:
            raise ValueError(f"restore_writes entry missing 'value': {entry!r}")
        if isinstance(entry.get("variable"), str) and entry["variable"].strip():
            return entry["variable"].strip(), entry["value"]
        if isinstance(entry.get("name"), str) and entry["name"].strip():
            task = str(entry.get("task") or "").strip()
            var = f"{task}:{entry['name'].strip()}" if task else entry["name"].strip()
            return var, entry["value"]
        raise ValueError(f"restore_writes entry missing variable/name: {entry!r}")
    if isinstance(entry, (tuple, list)) and len(entry) == 2:
        return str(entry[0]), entry[1]
    raise ValueError(f"Unsupported restore_writes entry: {entry!r}")


def _default_logger_snapshot(plc: PviClient) -> dict[str, Any]:
    """Capture a read-only aggregate logger snapshot via tools/plc_logger_read.py."""
    logger_script = REPO_ROOT / "tools" / "plc_logger_read.py"
    if not logger_script.is_file():
        return {"ok": False, "error": f"Logger helper not found: {logger_script}"}
    try:
        spec = importlib.util.spec_from_file_location("_br_plc_scenario_logger", logger_script)
        if spec is None or spec.loader is None:
            return {"ok": False, "error": f"Failed to load logger helper: {logger_script}"}
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        target, target_cfg = plc.service._resolve(plc.target_name)
        project_cfg = plc.project_config if isinstance(plc.project_config, dict) else {}
        toolchain_id = str(project_cfg.get("toolchain") or "").strip() or None
        chain = resolve_toolchain(toolchain_id)
        return mod.diagnose_loggers(
            target=plc.target_name,
            pvi_transfer_path=chain.pvi_transfer_exe,
            min_severity="warning",
            max_entries=50,
            config=project_cfg or target_cfg,
            target_ip=target.ip,
            target_role=target.role,
            require_config_opt_in=False,
            timeout_seconds=60,
            repo_root=REPO_ROOT,
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc), "error_type": type(exc).__name__}


class ScenarioContext:
    """Execution context yielded by `ScenarioRunner.run()`."""

    def __init__(self, runner: ScenarioRunner) -> None:
        self._runner = runner
        self.plc = runner.plc
        self.steps: list[dict[str, Any]] = []
        self.notes: list[str] = []
        self._cleanups: list[tuple[str, Callable[[], Any]]] = []
        self.report: dict[str, Any] | None = None

    def note(self, message: str) -> None:
        self.notes.append(str(message))

    def on_cleanup(self, fn: Callable[[], Any], *, name: str | None = None) -> None:
        label = str(name or getattr(fn, "__name__", "cleanup"))
        self._cleanups.append((label, fn))

    def step(self, name: str, fn: Callable[[], Any]) -> Any:
        started_iso = datetime.now(UTC).isoformat()
        started = time.monotonic()
        entry: dict[str, Any] = {
            "name": str(name),
            "started_at": started_iso,
            "status": "RUNNING",
        }
        self.steps.append(entry)
        try:
            result = fn()
        except Exception as exc:
            entry["status"] = "FAIL"
            entry["ended_at"] = datetime.now(UTC).isoformat()
            entry["duration_ms"] = int((time.monotonic() - started) * 1000)
            entry["error_type"] = type(exc).__name__
            entry["error"] = str(exc)
            entry["traceback"] = traceback.format_exc()
            raise
        entry["status"] = "PASS"
        entry["ended_at"] = datetime.now(UTC).isoformat()
        entry["duration_ms"] = int((time.monotonic() - started) * 1000)
        if result is not None:
            entry["result"] = _json_safe(result)
        return result

    def assert_eventually(
        self,
        variable: VariableRef | str | Sequence[VariableRef | str],
        predicate: Callable[[Any], bool],
        *,
        timeout_s: float = 10.0,
        interval_s: float = 0.05,
        name: str | None = None,
    ) -> dict[str, Any]:
        if name is None:
            if isinstance(variable, (str, VariableRef)):
                label = f"assert_eventually({variable.canonical if isinstance(variable, VariableRef) else variable})"
            else:
                label = f"assert_eventually({len(variable)} vars)"
        else:
            label = name
        return self.step(
            label,
            lambda: self.plc.wait_until(
                variable,
                predicate,
                timeout_s=timeout_s,
                interval_s=interval_s,
            ),
        )

    def assert_true(
        self,
        condition: bool,
        message: str = "Assertion failed",
        *,
        name: str | None = None,
    ) -> bool:
        def _check() -> bool:
            if not condition:
                raise AssertionError(message)
            return True

        return self.step(name or "assert_true", _check)


class ScenarioRunner:
    """Structured closed-loop regression runner built on top of `PviClient`."""

    def __init__(
        self,
        plc: PviClient,
        *,
        name: str,
        report_dir: str | Path = "var/scenarios",
        trace_variables: Sequence[VariableRef | str] | None = None,
        trace_interval_ms: int = 20,
        trace_duration_seconds: int = 300,
        auto_logger_on_fail: bool = True,
        auto_restore: bool = True,
        restore_writes: Sequence[Any] | None = None,
        raise_on_fail: bool = True,
        logger_fetcher: Callable[[PviClient], dict[str, Any]] | None = None,
    ) -> None:
        if not str(name or "").strip():
            raise ValueError("Scenario name must not be empty")
        self.plc = plc
        self.name = str(name).strip()
        self.report_dir = Path(report_dir)
        self.trace_variables = list(trace_variables) if trace_variables else []
        self.trace_interval_ms = int(trace_interval_ms)
        self.trace_duration_seconds = int(trace_duration_seconds)
        self.auto_logger_on_fail = bool(auto_logger_on_fail)
        self.auto_restore = bool(auto_restore)
        self.restore_writes = list(restore_writes) if restore_writes else []
        self.raise_on_fail = bool(raise_on_fail)
        self._logger_fetcher = logger_fetcher or _default_logger_snapshot
        self.last_report: dict[str, Any] | None = None

    def _collect_restore_writes(self) -> list[Any]:
        entries: list[Any] = []
        if isinstance(self.plc.project_config, dict):
            eff_pvi = resolve_effective_pvi(
                self.plc.project_config,
                target_name=self.plc.target_name,
            )
            cfg_restores = eff_pvi.get("restore_writes")
            if isinstance(cfg_restores, list):
                entries.extend(cfg_restores)
        entries.extend(self.restore_writes)
        return entries

    @staticmethod
    def _render_markdown(report: dict[str, Any]) -> str:
        lines = [
            f"# Scenario Report: {report['name']}",
            "",
            f"- **Status**: `{report['status']}` (`ok={report['ok']}`)",
            f"- **Target**: `{report['target']}`",
            f"- **Started**: `{report['started_at']}`",
            f"- **Ended**: `{report['ended_at']}`",
            f"- **Duration**: `{report['duration_ms']} ms`",
            f"- **Restore OK**: `{report['restore_ok']}`",
        ]
        trace = report.get("trace")
        if isinstance(trace, dict) and trace.get("trace_id"):
            lines.append(
                f"- **Trace**: `{trace.get('trace_id')}` "
                f"(samples={trace.get('sample_count')}, dropped={trace.get('dropped_samples')}, "
                f"file=`{trace.get('trace_file')}`)"
            )
        lines.extend(["", "## Steps", "", "| # | Step | Status | Duration (ms) | Detail |", "| :---: | :--- | :---: | :---: | :--- |"])
        for idx, step in enumerate(report.get("steps") or [], start=1):
            detail = step.get("error") or ""
            if len(detail) > 120:
                detail = detail[:117] + "..."
            detail = detail.replace("|", "\\|").replace("\n", " ")
            lines.append(
                f"| {idx} | {step.get('name')} | `{step.get('status')}` | "
                f"{step.get('duration_ms', 0)} | {detail} |"
            )

        if report.get("error"):
            lines.extend(["", "## Failure", "", f"- **{report.get('error_type')}**: `{report.get('error')}`"])

        logger_snap = report.get("logger_snapshot")
        if isinstance(logger_snap, dict):
            lines.extend(["", "## Logger Snapshot", ""])
            lines.append(f"- **ok**: `{logger_snap.get('ok')}`")
            if logger_snap.get("error"):
                lines.append(f"- **error**: `{logger_snap.get('error')}`")
            if "total_entries" in logger_snap:
                lines.append(f"- **total_entries**: `{logger_snap.get('total_entries')}`")
            if logger_snap.get("output_path"):
                lines.append(f"- **output_path**: `{logger_snap.get('output_path')}`")

        restore_results = report.get("restore_results") or []
        cleanup_results = report.get("cleanup_results") or []
        if restore_results or cleanup_results:
            lines.extend(["", "## Restore & Cleanup", ""])
            for item in cleanup_results:
                status = "OK" if item.get("ok") else f"FAIL ({item.get('error')})"
                lines.append(f"- cleanup `{item.get('name')}`: {status}")
            for item in restore_results:
                status = "OK" if item.get("ok") else f"FAIL ({item.get('error')})"
                lines.append(f"- restore `{item.get('variable')}` = `{item.get('value')}`: {status}")

        lines.append("")
        return "\n".join(lines)

    @contextmanager
    def run(self) -> Iterator[ScenarioContext]:
        ctx = ScenarioContext(self)
        started_dt = datetime.now(UTC)
        started_mono = time.monotonic()
        trace_info: dict[str, Any] | None = None
        trace_id: str | None = None
        logger_snapshot: dict[str, Any] | None = None
        caught_exc: Exception | None = None
        error_tb: str | None = None

        if self.trace_variables:
            try:
                started_trace = self.plc.start_trace(
                    self.trace_variables,
                    duration_seconds=self.trace_duration_seconds,
                    interval_ms=self.trace_interval_ms,
                )
                trace_id = str(started_trace.get("trace_id") or "") or None
                trace_info = _json_safe(started_trace)
            except Exception as exc:
                trace_info = {"ok": False, "error": str(exc), "error_type": type(exc).__name__}

        try:
            yield ctx
        except Exception as exc:
            caught_exc = exc
            error_tb = traceback.format_exc()
            if self.auto_logger_on_fail:
                try:
                    logger_snapshot = _json_safe(self._logger_fetcher(self.plc))
                except Exception as log_exc:
                    logger_snapshot = {
                        "ok": False,
                        "error": str(log_exc),
                        "error_type": type(log_exc).__name__,
                    }
        finally:
            if trace_id:
                try:
                    trace_info = _json_safe(self.plc.stop_trace(trace_id))
                except Exception as trace_exc:
                    trace_info = {
                        **(trace_info or {}),
                        "stop_error": str(trace_exc),
                    }

            cleanup_results: list[dict[str, Any]] = []
            restore_results: list[dict[str, Any]] = []
            restore_ok = True

            if self.auto_restore:
                for label, fn in reversed(ctx._cleanups):
                    try:
                        fn()
                        cleanup_results.append({"name": label, "ok": True})
                    except Exception as clean_exc:
                        restore_ok = False
                        cleanup_results.append(
                            {
                                "name": label,
                                "ok": False,
                                "error_type": type(clean_exc).__name__,
                                "error": str(clean_exc),
                            }
                        )

                for raw_entry in self._collect_restore_writes():
                    var_name = repr(raw_entry)
                    val: Any = None
                    try:
                        var_name, val = _normalize_restore_entry(raw_entry)
                        write_res = self.plc.write(var_name, val, execute=True)
                        ok = bool(write_res.get("ok")) and write_res.get("readback_matches", True) is not False
                        if not ok:
                            restore_ok = False
                        restore_results.append(
                            {
                                "variable": var_name,
                                "value": _json_safe(val),
                                "ok": ok,
                                "readback": _json_safe(write_res.get("readback")),
                                "error": None if ok else str(write_res.get("error") or "Restore write/readback failed"),
                            }
                        )
                    except Exception as restore_exc:
                        restore_ok = False
                        restore_results.append(
                            {
                                "variable": var_name,
                                "value": _json_safe(val),
                                "ok": False,
                                "error_type": type(restore_exc).__name__,
                                "error": str(restore_exc),
                            }
                        )

            ended_dt = datetime.now(UTC)
            status = "PASS" if caught_exc is None else "FAIL"
            timestamp = started_dt.strftime("%Y%m%d_%H%M%S")
            stem = f"{timestamp}_{_safe_filename(self.name)}"

            report_root = self.report_dir if self.report_dir.is_absolute() else (REPO_ROOT / self.report_dir)
            report_root.mkdir(parents=True, exist_ok=True)
            json_path = report_root / f"{stem}.json"
            md_path = report_root / f"{stem}.md"

            report: dict[str, Any] = {
                "name": self.name,
                "status": status,
                "ok": (status == "PASS" and restore_ok),
                "target": self.plc.target_name,
                "started_at": started_dt.isoformat(),
                "ended_at": ended_dt.isoformat(),
                "duration_ms": int((time.monotonic() - started_mono) * 1000),
                "steps": ctx.steps,
                "notes": ctx.notes,
                "error_type": type(caught_exc).__name__ if caught_exc is not None else None,
                "error": str(caught_exc) if caught_exc is not None else None,
                "traceback": error_tb,
                "trace": trace_info,
                "logger_snapshot": logger_snapshot,
                "restore_ok": restore_ok,
                "cleanup_results": cleanup_results,
                "restore_results": restore_results,
                "json_report_path": str(json_path),
                "markdown_report_path": str(md_path),
            }
            json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            md_path.write_text(self._render_markdown(report), encoding="utf-8")
            self.last_report = report
            ctx.report = report

        if caught_exc is not None and self.raise_on_fail:
            raise caught_exc
