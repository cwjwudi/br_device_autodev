"""Phase 4 unit tests for ScenarioRunner."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from br_plc_toolchain import ScenarioRunner


class _FakePviClient:
    def __init__(self, *, project_config: dict[str, Any] | None = None, fail_restore_var: str | None = None) -> None:
        self.target_name = "arsim"
        self.project_config = project_config or {
            "pvi": {
                "write_policy": "allow_all",
                "restore_writes": [
                    {"variable": "Main:bStart", "value": False},
                    {"task": "Main", "name": "nMode", "value": 0},
                ],
            }
        }
        self.fail_restore_var = fail_restore_var
        self.values: dict[str, Any] = {"Main:eState": 0, "Main:bStart": False, "Main:nMode": 0}
        self.writes: list[tuple[str, Any]] = []
        self.trace_started = False
        self.trace_stopped = False

    def read(self, variable: str) -> dict[str, Any]:
        return {"ok": True, "variable": variable, "value": self.values.get(variable)}

    def write(self, variable: str, value: Any, *, execute: bool = True, session_id: str | None = None) -> dict[str, Any]:
        self.writes.append((variable, value))
        if self.fail_restore_var and variable == self.fail_restore_var:
            return {"ok": False, "variable": variable, "error": "simulated restore failure", "readback_matches": False}
        self.values[variable] = value
        return {"ok": True, "variable": variable, "value": value, "readback": value, "readback_matches": True}

    def wait_until(self, variable: str, predicate, *, timeout_s: float = 10.0, interval_s: float = 0.05) -> dict[str, Any]:
        val = self.values.get(variable)
        if predicate(val):
            return {"ok": True, "variable": variable, "value": val, "elapsed_ms": 1, "polls": 1}
        raise TimeoutError(f"wait_until timed out for {variable}; value={val!r}")

    def start_trace(self, variables, *, duration_seconds: int = 30, interval_ms: int = 100) -> dict[str, Any]:
        self.trace_started = True
        return {
            "ok": True,
            "trace_id": "trace-fake-001",
            "variables": list(variables),
            "interval_ms": interval_ms,
            "status": "running",
        }

    def stop_trace(self, trace_id: str) -> dict[str, Any]:
        self.trace_stopped = True
        return {
            "ok": True,
            "trace_id": trace_id,
            "status": "stopped",
            "sample_count": 12,
            "dropped_samples": 0,
            "trace_file": "var/traces/trace-fake-001.jsonl",
        }


def test_scenario_runner_pass_produces_reports_stops_trace_and_restores(tmp_path: Path) -> None:
    plc = _FakePviClient()
    cleanup_called = []
    logger_called = []

    runner = ScenarioRunner(
        plc,  # type: ignore[arg-type]
        name="pass_cycle",
        report_dir=tmp_path,
        trace_variables=["Main:eState"],
        trace_interval_ms=20,
        auto_logger_on_fail=True,
        auto_restore=True,
        logger_fetcher=lambda _plc: logger_called.append(True) or {"ok": True, "total_entries": 0},
    )

    with runner.run() as ctx:
        ctx.on_cleanup(lambda: cleanup_called.append("done"), name="custom_cleanup")
        ctx.step("start", lambda: (plc.write("Main:bStart", True, execute=True), plc.values.__setitem__("Main:eState", 3)))
        ctx.assert_eventually("Main:eState", lambda v: v == 3, timeout_s=1.0)

    report = runner.last_report
    assert report is not None
    assert report["status"] == "PASS"
    assert report["ok"] is True
    assert report["restore_ok"] is True
    assert plc.trace_started and plc.trace_stopped
    assert report["trace"]["trace_file"] == "var/traces/trace-fake-001.jsonl"
    assert cleanup_called == ["done"]
    assert logger_called == []
    assert plc.values["Main:bStart"] is False
    assert plc.values["Main:nMode"] == 0
    assert Path(report["json_report_path"]).is_file()
    assert Path(report["markdown_report_path"]).is_file()
    saved = json.loads(Path(report["json_report_path"]).read_text(encoding="utf-8"))
    assert saved["status"] == "PASS"
    assert len(saved["steps"]) == 2


def test_scenario_runner_fail_captures_logger_and_still_restores(tmp_path: Path) -> None:
    plc = _FakePviClient()

    runner = ScenarioRunner(
        plc,  # type: ignore[arg-type]
        name="fail_cycle",
        report_dir=tmp_path,
        trace_variables=["Main:eState"],
        auto_logger_on_fail=True,
        auto_restore=True,
        logger_fetcher=lambda _plc: {"ok": True, "total_entries": 2, "entries": [{"severity": "Error"}]},
    )

    with pytest.raises(TimeoutError):
        with runner.run() as ctx:
            ctx.step("set_start", lambda: plc.write("Main:bStart", True, execute=True))
            ctx.assert_eventually("Main:eState", lambda v: v == 99, timeout_s=0.1)

    report = runner.last_report
    assert report is not None
    assert report["status"] == "FAIL"
    assert report["ok"] is False
    assert report["restore_ok"] is True
    assert plc.trace_stopped is True
    assert report["logger_snapshot"]["ok"] is True
    assert report["logger_snapshot"]["total_entries"] == 2
    assert plc.values["Main:bStart"] is False
    md_text = Path(report["markdown_report_path"]).read_text(encoding="utf-8")
    assert "## Failure" in md_text
    assert "## Logger Snapshot" in md_text


def test_scenario_runner_reports_restore_failure_explicitly(tmp_path: Path) -> None:
    plc = _FakePviClient(fail_restore_var="Main:bStart")

    runner = ScenarioRunner(
        plc,  # type: ignore[arg-type]
        name="restore_fail",
        report_dir=tmp_path,
        auto_restore=True,
    )

    with runner.run() as ctx:
        ctx.step("noop", lambda: True)

    report = runner.last_report
    assert report is not None
    assert report["status"] == "PASS"
    assert report["restore_ok"] is False
    assert report["ok"] is False
    failed_items = [item for item in report["restore_results"] if not item["ok"]]
    assert len(failed_items) == 1
    assert failed_items[0]["variable"] == "Main:bStart"
