"""Host-side controller, CSV parser, and retriever for official B&R CoTrace (Phase 5-D).

Controls the thin PLC-side ``CoTraceAgent`` wrapper (``gCoTraceAgent``) via
policy-enforced PVI writes/reads, retrieves the official CSV produced by
``CoTraceDataSaveCsv`` (via local ARsim USER partition or FTP), and parses
it into structured waveform statistics and TraceManager-compatible JSONL.
"""

from __future__ import annotations

import csv
import ftplib
import json
import math
import shutil
import statistics
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Sequence

from br_plc_toolchain.services.runtime_pvi import MAX_WRITE_BATCH


# Official status codes from B&R CoTrace.var
COTRACE_STATUS_CODES: dict[int, str] = {
    0: "OK",
    1096810516: "coTRACE_INF_ALREADY_DONE",
    -1050673151: "coTRACE_ERR_OUT_OF_MEMORY",
    -2124414974: "coTRACE_ERR_INVALID_ARG",
    -1050673149: "coTRACE_ERR_FAILED",
    -2124414972: "coTRACE_ERR_ACCESS_DENIED",
    -2124414971: "coTRACE_ERR_INVALID_IDENT",
    -2124414960: "coTRACE_ERR_NOT_POSSIBLE",
    -2124414959: "coTRACE_ERR_UNKNOWN_PROVIDER",
    -2124414958: "coTRACE_ERR_INVALID_DP_NAME",
    -2124414957: "coTRACE_ERR_NOT_AVAILABLE",
    -2124414955: "coTRACE_ERR_UNSUPPORTED_TYPE",
    -2124414954: "coTRACE_ERR_INCOMPLETE_CONFIG",
    -2124414953: "coTRACE_ERR_REF_NOT_FOUND",
    -2124414952: "coTRACE_ERR_NOT_EXISTS",
    -2124414951: "coTRACE_ERR_END_REACHED",
    -2124414950: "coTRACE_ERR_FILEIO_FAILED",
}

# Official CoTraceRecorderStateEnum from CoTrace.typ
COTRACE_RECORDER_STATES: dict[int, str] = {
    1: "DISABLED",
    2: "NOT_CONFIGURED",
    3: "READY_TO_APPLY",
    10: "CONFIG_PROCESSING",
    11: "CONFIG_APPLIED",
    20: "WAIT_START_TRIGGER",
    21: "WAIT_STOP_EVENT",
    22: "PROCESS_DATA",
    23: "DATA_AVAILABLE",
    80: "CONFIGURE_FAILED",
    81: "RECORD_ABORTED",
    82: "RECORD_FAILURE",
}

# Official CoTraceTriggerConditionEnum from CoTrace.typ
COTRACE_TRIGGER_CONDITIONS: dict[str, int] = {
    "in_window": 20,
    "enter_window": 24,
    "out_of_window": 30,
    "leave_window": 34,
    "above_threshold": 40,
    "goes_above_window": 44,
    "below_threshold": 50,
    "goes_below_window": 54,
}

AGENT_STATE_NAMES: dict[int, str] = {
    0: "IDLE",
    10: "RESET_OLD",
    20: "CREATE_CONFIG",
    30: "SET_TIMING",
    35: "SET_OPT_PARAMS",
    40: "ADD_DATAPOINTS",
    45: "ADD_TRIGGER",
    50: "RECORDING",
    60: "SAVE_CSV",
    70: "DONE",
    90: "ERROR",
}


def describe_cotrace_status(status_id: int | None) -> str:
    if status_id is None:
        return "UNKNOWN"
    code = int(status_id)
    return COTRACE_STATUS_CODES.get(code, f"UNKNOWN_STATUS({code})")


@dataclass(frozen=True, slots=True)
class CoTraceSpec:
    """Declarative configuration for one official B&R CoTrace recording."""

    data_points: Sequence[str]
    duration_seconds: float = 1.0
    sample_time_seconds: float = 0.0
    pv_task_class: int = 1
    trigger_offset_seconds: float = 0.0
    trigger_data_point: str | None = None
    trigger_condition: str | int | None = None
    trigger_threshold: float = 0.0
    trigger_window: float = 0.0
    file_device: str = "USER"
    file_name: str = ""
    column_separator: str = ","
    decimal_mark: str = "."
    agent_var: str = "gCoTraceAgent"

    def validate(self) -> list[str]:
        dps = [str(dp).strip() for dp in self.data_points if str(dp).strip()]
        if not dps:
            raise ValueError("data_points must be a non-empty sequence of CoTrace datapoint names")
        if len(dps) > 16:
            raise ValueError("CoTraceAgent supports at most 16 data_points per recording")
        if self.duration_seconds <= 0:
            raise ValueError("duration_seconds must be positive")
        if self.sample_time_seconds < 0:
            raise ValueError("sample_time_seconds must be non-negative")
        if not 1 <= int(self.pv_task_class) <= 8:
            raise ValueError("pv_task_class must be between 1 and 8")
        if self.trigger_data_point:
            self.resolve_trigger_condition()
        return dps

    def resolve_trigger_condition(self) -> int:
        if self.trigger_condition is None:
            return COTRACE_TRIGGER_CONDITIONS["goes_above_window"]
        if isinstance(self.trigger_condition, int):
            return int(self.trigger_condition)
        key = str(self.trigger_condition).strip().lower()
        if key not in COTRACE_TRIGGER_CONDITIONS:
            raise ValueError(
                f"Unknown trigger_condition {self.trigger_condition!r}; "
                f"expected one of {', '.join(sorted(COTRACE_TRIGGER_CONDITIONS))}"
            )
        return COTRACE_TRIGGER_CONDITIONS[key]


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    rank = (pct / 100.0) * (len(sorted_vals) - 1)
    lo, hi = math.floor(rank), math.ceil(rank)
    if lo == hi:
        return sorted_vals[lo]
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (rank - lo)


def _parse_number(text: str, decimal_mark: str) -> float | int | str | None:
    raw = text.strip()
    if raw == "":
        return None
    norm = raw.replace(decimal_mark, ".") if decimal_mark != "." else raw
    try:
        val = float(norm)
        if val.is_integer() and "." not in norm and "e" not in norm.lower():
            return int(val)
        return val
    except ValueError:
        return raw


def parse_cotrace_csv(
    csv_path: str | Path,
    *,
    jsonl_out: str | Path | None = None,
    column_separator: str | None = None,
    decimal_mark: str = ".",
) -> dict[str, Any]:
    """Parse an official B&R ``CoTraceDataSaveCsv`` CSV file into structured stats + optional JSONL."""
    path = Path(csv_path)
    if not path.is_file():
        raise FileNotFoundError(f"CoTrace CSV file not found: {path}")

    lines = [
        line
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines()
        if line.strip()
    ]
    if not lines:
        raise ValueError(f"CoTrace CSV file is empty: {path}")

    # Auto-detect delimiter from header line (or default ';' when decimal_mark is ',')
    sep = column_separator
    if not sep:
        if decimal_mark == ",":
            sep = ";"
        else:
            header_probe = lines[0]
            sep = ";" if header_probe.count(";") > header_probe.count(",") else ","

    # Locate the header row (first row with >=2 columns whose following row starts with a numeric time)
    header_idx = 0
    for idx in range(len(lines) - 1):
        cols = next(csv.reader([lines[idx]], delimiter=sep))
        next_cols = next(csv.reader([lines[idx + 1]], delimiter=sep))
        if len(cols) >= 2 and len(next_cols) >= 2:
            first_next = _parse_number(next_cols[0], decimal_mark)
            if isinstance(first_next, (int, float)):
                header_idx = idx
                break

    headers = [c.strip() for c in next(csv.reader([lines[header_idx]], delimiter=sep))]
    # Drop trailing empty column caused by trailing separator
    while headers and headers[-1] == "":
        headers.pop()
    if len(headers) < 2:
        raise ValueError(f"Invalid CoTrace CSV header in {path}: {headers!r}")

    # Official B&R CoTraceDataSaveCsv emits: EpochTimestamp,SiosTimeUsec,RelativeTime,<dp1>,<dp2>,...
    meta_time_cols = {"EpochTimestamp", "SiosTimeUsec", "RelativeTime"}
    if "RelativeTime" in headers:
        time_idx = headers.index("RelativeTime")
        time_col = "RelativeTime"
        var_indices = [i for i, h in enumerate(headers) if h not in meta_time_cols]
    else:
        time_idx = 0
        time_col = headers[0]
        var_indices = list(range(1, len(headers)))

    var_names = [headers[i] for i in var_indices]
    times_s: list[float] = []
    rows: list[tuple[float, list[Any]]] = []

    for raw_line in lines[header_idx + 1 :]:
        cols = next(csv.reader([raw_line], delimiter=sep))
        if len(cols) <= time_idx:
            continue
        t_val = _parse_number(cols[time_idx], decimal_mark)
        if not isinstance(t_val, (int, float)):
            continue
        t_sec = float(t_val)
        vals = [
            _parse_number(cols[i], decimal_mark) if i < len(cols) else None
            for i in var_indices
        ]
        times_s.append(t_sec)
        rows.append((t_sec, vals))

    deltas_ms = sorted(
        (times_s[i] - times_s[i - 1]) * 1000.0
        for i in range(1, len(times_s))
        if times_s[i] >= times_s[i - 1]
    )

    col_stats: dict[str, dict[str, Any]] = {}
    for col_idx, name in enumerate(var_names):
        nums = [
            float(row_vals[col_idx])
            for _, row_vals in rows
            if isinstance(row_vals[col_idx], (int, float))
        ]
        if nums:
            col_stats[name] = {
                "min": min(nums),
                "max": max(nums),
                "first": nums[0],
                "last": nums[-1],
            }

    jsonl_path_str: str | None = None
    if jsonl_out is not None:
        out_path = Path(jsonl_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        t0 = times_s[0] if times_s else 0.0
        with out_path.open("w", encoding="utf-8") as stream:
            header_rec = {
                "kind": "header",
                "sampling_mode": "cotrace_official",
                "source_csv": str(path.resolve()),
                "time_column": time_col,
                "variables": var_names,
                "sample_count": len(rows),
                "converted_at": datetime.now(UTC).isoformat(),
            }
            stream.write(json.dumps(header_rec, ensure_ascii=False, separators=(",", ":")) + "\n")
            for t_sec, vals in rows:
                sample_rec = {
                    "kind": "sample",
                    "t_ms": round((t_sec - t0) * 1000.0, 4),
                    "t_s": t_sec,
                    "values": vals,
                    "errors": [],
                }
                stream.write(json.dumps(sample_rec, ensure_ascii=False, separators=(",", ":")) + "\n")
            footer_rec = {
                "kind": "footer",
                "state": "completed",
                "sampling_mode": "cotrace_official",
                "sample_count": len(rows),
            }
            stream.write(json.dumps(footer_rec, ensure_ascii=False, separators=(",", ":")) + "\n")
        jsonl_path_str = str(out_path.resolve())

    return {
        "ok": True,
        "csv_path": str(path.resolve()),
        "jsonl_path": jsonl_path_str,
        "time_column": time_col,
        "variables": var_names,
        "sample_count": len(rows),
        "start_time_s": times_s[0] if times_s else None,
        "end_time_s": times_s[-1] if times_s else None,
        "duration_s": round(times_s[-1] - times_s[0], 6) if len(times_s) >= 2 else 0.0,
        "interval_p50_ms": round(_percentile(deltas_ms, 50), 4) if deltas_ms else None,
        "interval_p95_ms": round(_percentile(deltas_ms, 95), 4) if deltas_ms else None,
        "interval_mean_ms": round(statistics.mean(deltas_ms), 4) if deltas_ms else None,
        "column_stats": col_stats,
    }


def fetch_cotrace_csv(
    *,
    remote_filename: str,
    dest_dir: str | Path,
    base_name: str = "",
    local_user_dir: str | Path | None = None,
    ftp_host: str | None = None,
    ftp_port: int = 21,
    ftp_user: str = "anonymous",
    ftp_password: str = "",
    ftp_dir: str = "",
) -> Path:
    """Retrieve a ``CoTraceDataSaveCsv`` output file from local ARsim USER dir or PLC FTP.

    B&R ``CoTraceDataSaveCsv`` produces ``<FileName>_001.csv`` (plus an index
    ``<FileName>.csv``); we probe ``_001.csv`` as well as the reported
    ``remote_filename`` for maximum compatibility across AR versions.
    """
    target_dir = Path(dest_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    candidates: list[str] = []
    for name in (
        f"{base_name}_001.csv" if base_name else "",
        remote_filename,
        f"{base_name}000.csv" if base_name else "",
    ):
        if name and name not in candidates:
            candidates.append(name)

    if local_user_dir is not None:
        user_dir = Path(local_user_dir)
        for cand in candidates:
            src_path = user_dir / cand
            if src_path.is_file():
                dest_path = target_dir / Path(cand).name
                shutil.copy2(src_path, dest_path)
                return dest_path
        raise FileNotFoundError(
            f"CoTrace CSV not found in local USER directory {user_dir}; tried {candidates}"
        )

    if ftp_host:
        last_err: Exception | None = None
        with ftplib.FTP() as ftp:
            ftp.connect(str(ftp_host), int(ftp_port), timeout=15)
            ftp.login(str(ftp_user), str(ftp_password))
            if ftp_dir:
                ftp.cwd(str(ftp_dir))
            for cand in candidates:
                dest_path = target_dir / Path(cand).name
                try:
                    with dest_path.open("wb") as stream:
                        ftp.retrbinary(f"RETR {cand}", stream.write)
                    return dest_path
                except ftplib.error_perm as exc:
                    last_err = exc
                    dest_path.unlink(missing_ok=True)
        raise FileNotFoundError(
            f"CoTrace CSV not found on FTP {ftp_host}; tried {candidates}: {last_err}"
        )

    raise ValueError("Either local_user_dir or ftp_host is required to retrieve CoTrace CSV files")


class CoTraceClient:
    """High-level controller for the PLC-side ``CoTraceAgent`` via ``PviClient``."""

    def __init__(self, pvi_client: Any, *, agent_var: str = "gCoTraceAgent") -> None:
        self.client = pvi_client
        self.agent_var = agent_var.strip()

    def _var(self, suffix: str) -> str:
        return f"{self.agent_var}.{suffix}"

    def status(self) -> dict[str, Any]:
        """Read ``gCoTraceAgent.Status`` (strictly read-only)."""
        fields = [
            "Status.State",
            "Status.Busy",
            "Status.Done",
            "Status.DataAvailable",
            "Status.Saved",
            "Status.Error",
            "Status.ErrorStep",
            "Status.StatusID",
            "Status.RecorderState",
            "Status.OutputFileName",
            "Status.RunCounter",
        ]
        res = self.client.read_many([self._var(f) for f in fields])
        vals = res.get("values") or {}
        errs = res.get("errors") or {}
        if errs:
            return {
                "ok": False,
                "agent_var": self.agent_var,
                "errors": errs,
            }

        def _get(f: str, default: Any = None) -> Any:
            item = vals.get(self._var(f))
            return item.get("value", default) if isinstance(item, dict) else default

        state_code = int(_get("Status.State", 0) or 0)
        status_id = int(_get("Status.StatusID", 0) or 0)
        rec_state = int(_get("Status.RecorderState", 0) or 0)
        return {
            "ok": True,
            "agent_var": self.agent_var,
            "state": state_code,
            "state_name": AGENT_STATE_NAMES.get(state_code, f"UNKNOWN({state_code})"),
            "busy": bool(_get("Status.Busy", False)),
            "done": bool(_get("Status.Done", False)),
            "data_available": bool(_get("Status.DataAvailable", False)),
            "saved": bool(_get("Status.Saved", False)),
            "error": bool(_get("Status.Error", False)),
            "error_step": int(_get("Status.ErrorStep", 0) or 0),
            "status_id": status_id,
            "status_name": describe_cotrace_status(status_id),
            "recorder_state": rec_state,
            "recorder_state_name": COTRACE_RECORDER_STATES.get(rec_state, f"UNKNOWN({rec_state})"),
            "output_file_name": str(_get("Status.OutputFileName", "") or ""),
            "run_counter": int(_get("Status.RunCounter", 0) or 0),
        }

    def reset(self, *, execute: bool = False) -> dict[str, Any]:
        if not execute:
            raise PermissionError("CONFIRMATION_REQUIRED: CoTrace reset requires execute=true.")
        return self.client.write(self._var("Cmd.Reset"), True, execute=True)

    def _write_chunked(self, pairs: list[tuple[str, Any]], *, execute: bool) -> None:
        for i in range(0, len(pairs), MAX_WRITE_BATCH):
            chunk = pairs[i : i + MAX_WRITE_BATCH]
            res = self.client.write_many(chunk, execute=execute, stop_on_error=True, readback_wait_ms=20)
            if not res.get("ok"):
                raise RuntimeError(f"CoTrace configuration write failed: {res}")

    def run(
        self,
        spec: CoTraceSpec,
        *,
        execute: bool = False,
        timeout_seconds: float | None = None,
        poll_interval_s: float = 0.05,
        local_user_dir: str | Path | None = None,
        ftp_host: str | None = None,
        ftp_port: int = 21,
        ftp_user: str = "anonymous",
        ftp_password: str = "",
        ftp_dir: str = "",
        dest_dir: str | Path | None = None,
        convert_jsonl: bool = True,
    ) -> dict[str, Any]:
        """Configure, trigger, wait for official CoTrace recording, and optionally fetch & parse CSV."""
        if not execute:
            raise PermissionError(
                "CONFIRMATION_REQUIRED: CoTrace run writes PLC agent configuration and requires execute=true."
            )
        dps = spec.validate()
        file_name = spec.file_name.strip() or f"cotrace_{datetime.now(UTC):%Y%m%d_%H%M%S}"

        before = self.status()
        if not before.get("ok"):
            raise RuntimeError(
                f"CoTraceAgent ({self.agent_var}) is not reachable on target: {before.get('errors')}"
            )
        before_counter = int(before.get("run_counter") or 0)

        cfg_writes: list[tuple[str, Any]] = [
            (self._var("Cfg.TotalRecordingTime"), float(spec.duration_seconds)),
            (self._var("Cfg.TriggerOffsetTime"), float(spec.trigger_offset_seconds)),
            (self._var("Cfg.PlcSampleTime"), float(spec.sample_time_seconds)),
            (self._var("Cfg.PvTaskClass"), int(spec.pv_task_class)),
            (self._var("Cfg.DataPointCount"), len(dps)),
            (self._var("Cfg.TriggerEnabled"), bool(spec.trigger_data_point)),
            (self._var("Cfg.FileDevice"), str(spec.file_device)),
            (self._var("Cfg.FileName"), file_name),
            (self._var("Cfg.ColumnSeparator"), str(spec.column_separator or ",")),
            (self._var("Cfg.DecimalMark"), str(spec.decimal_mark or ".")),
        ]
        for idx, dp in enumerate(dps):
            cfg_writes.append((self._var(f"Cfg.DataPoints[{idx}]"), dp))
        if spec.trigger_data_point:
            cfg_writes.extend(
                [
                    (self._var("Cfg.TriggerDataPoint"), str(spec.trigger_data_point)),
                    (self._var("Cfg.TriggerCondition"), spec.resolve_trigger_condition()),
                    (self._var("Cfg.TriggerThreshold"), float(spec.trigger_threshold)),
                    (self._var("Cfg.TriggerWindow"), float(spec.trigger_window)),
                ]
            )

        self._write_chunked(cfg_writes, execute=True)
        # Trigger recording start
        self.client.write(self._var("Cmd.Start"), True, execute=True)

        budget = float(timeout_seconds) if timeout_seconds is not None else max(15.0, spec.duration_seconds + 15.0)
        deadline = time.monotonic() + budget
        final_status: dict[str, Any] = before
        while time.monotonic() < deadline:
            cur = self.status()
            final_status = cur
            if not cur.get("ok"):
                raise RuntimeError(f"Failed to poll CoTraceAgent status: {cur.get('errors')}")
            if int(cur.get("run_counter") or 0) > before_counter:
                if cur.get("error"):
                    return {
                        "ok": False,
                        "error_code": cur.get("status_name"),
                        "error": (
                            f"CoTrace failed at step {cur.get('error_step')}: "
                            f"{cur.get('status_name')} ({cur.get('status_id')})"
                        ),
                        "status": cur,
                    }
                if cur.get("saved") and cur.get("done"):
                    break
            time.sleep(max(0.01, float(poll_interval_s)))
        else:
            raise TimeoutError(
                f"COTRACE_TIMEOUT: CoTrace did not finish within {budget:.1f}s "
                f"(last_state={final_status.get('state_name')}, recorder={final_status.get('recorder_state_name')})"
            )

        remote_file = final_status.get("output_file_name") or f"{file_name}_001.csv"
        payload: dict[str, Any] = {
            "ok": True,
            "agent_var": self.agent_var,
            "file_device": spec.file_device,
            "remote_file": remote_file,
            "status": final_status,
        }

        if local_user_dir is not None or ftp_host:
            out_dir = Path(dest_dir) if dest_dir is not None else (Path(__file__).resolve().parents[3] / "var" / "traces")
            csv_local = fetch_cotrace_csv(
                remote_filename=remote_file,
                base_name=file_name,
                dest_dir=out_dir,
                local_user_dir=local_user_dir,
                ftp_host=ftp_host,
                ftp_port=ftp_port,
                ftp_user=ftp_user,
                ftp_password=ftp_password,
                ftp_dir=ftp_dir,
            )
            payload["remote_file"] = csv_local.name
            jsonl_target = csv_local.with_suffix(".jsonl") if convert_jsonl else None
            parsed = parse_cotrace_csv(
                csv_local,
                jsonl_out=jsonl_target,
                column_separator=spec.column_separator or None,
                decimal_mark=spec.decimal_mark or ".",
            )
            payload["csv_path"] = str(csv_local.resolve())
            payload["parsed"] = parsed

        return payload
