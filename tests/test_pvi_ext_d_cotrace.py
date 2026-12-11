"""Unit and CLI tests for Phase 5-D: official B&R CoTrace controller and CSV parser."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from br_plc_toolchain.cli.app import run_cli
from br_plc_toolchain.services.cotrace import (
    CoTraceClient,
    CoTraceSpec,
    describe_cotrace_status,
    parse_cotrace_csv,
)


def test_parse_cotrace_csv_comma_and_semicolon_and_jsonl(tmp_path: Path):
    csv_file = tmp_path / "trace000.csv"
    csv_file.write_text(
        "\n".join(
            [
                "Time [s],gPos,Main:gVel,gState",
                "0.000000,10.0,0.5,1",
                "0.001000,10.5,1.0,1",
                "0.002000,11.0,1.5,2",
                "0.003000,11.5,2.0,2",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    jsonl_file = tmp_path / "trace000.jsonl"
    parsed = parse_cotrace_csv(csv_file, jsonl_out=jsonl_file)
    assert parsed["ok"] is True
    assert parsed["variables"] == ["gPos", "Main:gVel", "gState"]
    assert parsed["sample_count"] == 4
    assert parsed["interval_p50_ms"] == pytest.approx(1.0, abs=1e-3)
    assert parsed["interval_p95_ms"] == pytest.approx(1.0, abs=1e-3)
    assert parsed["column_stats"]["gPos"]["min"] == 10.0
    assert parsed["column_stats"]["gPos"]["max"] == 11.5

    lines = [json.loads(line) for line in jsonl_file.read_text(encoding="utf-8").splitlines()]
    assert lines[0]["kind"] == "header" and lines[0]["sampling_mode"] == "cotrace_official"
    assert len([x for x in lines if x["kind"] == "sample"]) == 4
    assert lines[-1]["kind"] == "footer" and lines[-1]["sample_count"] == 4

    # Official B&R CoTraceDataSaveCsv 5-column format (EpochTimestamp, SiosTimeUsec, RelativeTime, ...)
    csv_official = tmp_path / "cli_official_001.csv"
    csv_official.write_text(
        "\n".join(
            [
                "EpochTimestamp,SiosTimeUsec,RelativeTime,gCoTraceTestCounter,gCoTraceTestWave",
                "1796955514.533000,14508000,-0.008000,998,499",
                "1796955514.541000,14516000,0.000000,999,499.5",
                "1796955514.549000,14524000,0.008000,1000,500",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    parsed_off = parse_cotrace_csv(csv_official)
    assert parsed_off["time_column"] == "RelativeTime"
    assert parsed_off["variables"] == ["gCoTraceTestCounter", "gCoTraceTestWave"]
    assert parsed_off["sample_count"] == 3
    assert parsed_off["interval_p50_ms"] == pytest.approx(8.0, abs=1e-3)
    assert parsed_off["column_stats"]["gCoTraceTestCounter"]["first"] == 998.0
    assert parsed_off["column_stats"]["gCoTraceTestCounter"]["last"] == 1000.0

    # German semicolon + comma decimal mark format
    csv_de = tmp_path / "trace_de000.csv"
    csv_de.write_text(
        "Time [s];gPos\n0,000;1,25\n0,002;2,50\n",
        encoding="utf-8",
    )
    parsed_de = parse_cotrace_csv(csv_de, decimal_mark=",")
    assert parsed_de["sample_count"] == 2
    assert parsed_de["interval_p50_ms"] == pytest.approx(2.0, abs=1e-3)
    assert parsed_de["column_stats"]["gPos"]["max"] == pytest.approx(2.5)


class _FakeCoTracePviClient:
    def __init__(self, user_dir: Path, *, inject_error: int = 0) -> None:
        self.user_dir = user_dir
        self.inject_error = inject_error
        self.vars: dict[str, Any] = {
            "gCoTraceAgent.Status.State": 0,
            "gCoTraceAgent.Status.Busy": False,
            "gCoTraceAgent.Status.Done": False,
            "gCoTraceAgent.Status.DataAvailable": False,
            "gCoTraceAgent.Status.Saved": False,
            "gCoTraceAgent.Status.Error": False,
            "gCoTraceAgent.Status.ErrorStep": 0,
            "gCoTraceAgent.Status.StatusID": 0,
            "gCoTraceAgent.Status.RecorderState": 1,
            "gCoTraceAgent.Status.OutputFileName": "",
            "gCoTraceAgent.Status.RunCounter": 0,
        }
        self._poll_count = 0

    def read_many(self, variables: list[str]) -> dict[str, Any]:
        if self.vars.get("gCoTraceAgent.Status.Busy"):
            self._poll_count += 1
            if self._poll_count >= 2:
                if self.inject_error:
                    self.vars["gCoTraceAgent.Status.State"] = 90
                    self.vars["gCoTraceAgent.Status.Busy"] = False
                    self.vars["gCoTraceAgent.Status.Error"] = True
                    self.vars["gCoTraceAgent.Status.ErrorStep"] = 40
                    self.vars["gCoTraceAgent.Status.StatusID"] = self.inject_error
                else:
                    fname = str(self.vars.get("gCoTraceAgent.Cfg.FileName") or "out") + "000.csv"
                    csv_path = self.user_dir / fname
                    csv_path.write_text(
                        "Time [s],gCounter,gSin\n0.000,1,0.1\n0.001,2,0.2\n0.002,3,0.3\n",
                        encoding="utf-8",
                    )
                    self.vars["gCoTraceAgent.Status.State"] = 70
                    self.vars["gCoTraceAgent.Status.Busy"] = False
                    self.vars["gCoTraceAgent.Status.Done"] = True
                    self.vars["gCoTraceAgent.Status.DataAvailable"] = True
                    self.vars["gCoTraceAgent.Status.Saved"] = True
                    self.vars["gCoTraceAgent.Status.RecorderState"] = 23
                    self.vars["gCoTraceAgent.Status.OutputFileName"] = fname
        return {
            "ok": True,
            "values": {name: {"value": self.vars.get(name)} for name in variables},
            "errors": {},
        }

    def write_many(self, pairs: list[tuple[str, Any]], *, execute: bool = True, **_: Any) -> dict[str, Any]:
        if not execute:
            raise PermissionError("execute=true required")
        for k, v in pairs:
            self.vars[k] = v
        return {"ok": True, "results": [{"ok": True, "variable": k} for k, _ in pairs]}

    def write(self, variable: str, value: Any, *, execute: bool = True) -> dict[str, Any]:
        if not execute:
            raise PermissionError("execute=true required")
        self.vars[variable] = value
        if variable.endswith("Cmd.Start") and value:
            self.vars["gCoTraceAgent.Status.RunCounter"] += 1
            self.vars["gCoTraceAgent.Status.State"] = 50
            self.vars["gCoTraceAgent.Status.Busy"] = True
            self.vars["gCoTraceAgent.Status.Done"] = False
            self.vars["gCoTraceAgent.Status.Saved"] = False
            self.vars["gCoTraceAgent.Status.Error"] = False
            self._poll_count = 0
        return {"ok": True, "variable": variable, "readback": value}


def test_cotrace_client_full_lifecycle_and_safety_gate(tmp_path: Path):
    user_dir = tmp_path / "USER"
    user_dir.mkdir()
    dest_dir = tmp_path / "fetched"
    fake = _FakeCoTracePviClient(user_dir)
    client = CoTraceClient(fake)

    spec = CoTraceSpec(
        data_points=["gCounter", "gSin"],
        duration_seconds=0.5,
        sample_time_seconds=0.001,
        pv_task_class=1,
        file_device="USER",
        file_name="cli_run",
    )

    # Safety gate: execute=False must be denied
    with pytest.raises(PermissionError, match="CONFIRMATION_REQUIRED"):
        client.run(spec, execute=False)

    res = client.run(
        spec,
        execute=True,
        poll_interval_s=0.01,
        local_user_dir=user_dir,
        dest_dir=dest_dir,
    )
    assert res["ok"] is True
    assert res["remote_file"] == "cli_run000.csv"
    assert Path(res["csv_path"]).is_file()
    assert res["parsed"]["sample_count"] == 3
    assert res["parsed"]["interval_p50_ms"] == pytest.approx(1.0, abs=1e-3)
    assert Path(res["parsed"]["jsonl_path"]).is_file()


def test_cotrace_client_reports_official_error_code(tmp_path: Path):
    fake = _FakeCoTracePviClient(tmp_path, inject_error=-2124414958)
    client = CoTraceClient(fake)
    spec = CoTraceSpec(data_points=["NoSuchVar"], duration_seconds=0.5)
    res = client.run(spec, execute=True, poll_interval_s=0.01)
    assert res["ok"] is False
    assert res["error_code"] == "coTRACE_ERR_INVALID_DP_NAME"
    assert describe_cotrace_status(-2124414950) == "coTRACE_ERR_FILEIO_FAILED"


def test_cli_cotrace_parse_command(tmp_path: Path):
    csv_file = tmp_path / "sample000.csv"
    csv_file.write_text("Time [s],gA\n0.000,1\n0.002,2\n", encoding="utf-8")
    jsonl_out = tmp_path / "sample.jsonl"
    code, payload, _ = run_cli(["cotrace", "parse", str(csv_file), "--jsonl-out", str(jsonl_out), "--json"])
    assert code == 0
    assert payload["ok"] is True
    assert payload["sample_count"] == 2
    assert jsonl_out.is_file()
