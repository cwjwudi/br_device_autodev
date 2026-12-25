"""CoTrace CLI extension (auto-loaded from br_plc_toolchain.ext)."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import time
from pathlib import Path
from typing import Any

from br_plc_toolchain.cli import _online_request, _resolve_pvi_family_for_args, _resolve_target_for_args
from br_plc_toolchain.errors import PlcError
from br_plc_toolchain.policy import check_write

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


def _to_number(val: str) -> int | float | str:
    s = val.strip()
    if not s:
        return s
    try:
        return int(s)
    except ValueError:
        pass
    try:
        return float(s)
    except ValueError:
        return s


def parse_cotrace_csv(csv_path: Path, *, jsonl_out: Path | None = None) -> dict[str, Any]:
    # Imported lazily: extensions load on every plc-cli start.
    import csv
    import statistics

    if not csv_path.is_file():
        raise PlcError("USAGE", f"CoTrace CSV file not found: {csv_path}")

    with open(csv_path, "r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames:
            raise PlcError("USAGE", f"Empty CoTrace CSV: {csv_path}")
        meta_cols = {"EpochTimestamp", "SiosTimeUsec", "RelativeTime"}
        dp_cols = [c for c in reader.fieldnames if c and c not in meta_cols]

        series: dict[str, list[float]] = {c: [] for c in dp_cols}
        rel_times: list[float] = []
        rows_count = 0
        jl_fh = open(jsonl_out, "w", encoding="utf-8") if jsonl_out else None
        try:
            for row in reader:
                rows_count += 1
                rt = _to_number(row.get("RelativeTime", ""))
                if isinstance(rt, (int, float)):
                    rel_times.append(float(rt))
                vals: dict[str, Any] = {}
                for col in dp_cols:
                    v = _to_number(row.get(col, ""))
                    vals[col] = v
                    if isinstance(v, (int, float)):
                        series[col].append(float(v))
                if jl_fh is not None:
                    rec = {
                        "t": rt,
                        "epoch": _to_number(row.get("EpochTimestamp", "")),
                        "sios_us": _to_number(row.get("SiosTimeUsec", "")),
                        "values": vals,
                    }
                    jl_fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        finally:
            if jl_fh is not None:
                jl_fh.close()

    channels: dict[str, dict[str, Any]] = {}
    for col, nums in series.items():
        if nums:
            channels[col] = {
                "count": len(nums),
                "min": min(nums),
                "max": max(nums),
                "mean": round(statistics.fmean(nums), 6),
                "first": nums[0],
                "last": nums[-1],
            }
        else:
            channels[col] = {"count": 0}

    duration_s = round((rel_times[-1] - rel_times[0]), 6) if len(rel_times) >= 2 else 0.0
    out: dict[str, Any] = {
        "csv": str(csv_path),
        "samples": rows_count,
        "duration_s": duration_s,
        "channels": channels,
    }
    if jsonl_out:
        out["jsonl"] = str(jsonl_out)
    return out


def _read_agent_status(fam: int, target: Any, agent: str, timeout: float) -> dict[str, Any]:
    prefix = f"{agent}.Status"
    res = _online_request(fam, "read", target, {"vars": [prefix]}, timeout)
    errs = res.get("errors") or {}
    if errs:
        first_err = next(iter(errs.values()))
        raise PlcError(
            str(first_err.get("code") or "VAR_NOT_FOUND"),
            f"CoTraceAgent '{agent}' not available on {target.ip}: {first_err.get('message', '')}",
            hint="Deploy PLC template files from src/br_plc_toolchain/ext/cotrace_agent/ and rebuild",
        )
    vals = res.get("values") or {}

    def _g(field: str, default: Any = None) -> Any:
        return vals.get(f"{prefix}.{field}", default)

    st = int(_g("State", 0) or 0)
    rs = int(_g("RecorderState", 0) or 0)
    sid = int(_g("StatusID", 0) or 0)
    return {
        "agent": agent,
        "target": target.ip,
        "state": st,
        "state_name": AGENT_STATE_NAMES.get(st, f"STATE_{st}"),
        "busy": bool(_g("Busy", False)),
        "done": bool(_g("Done", False)),
        "data_available": bool(_g("DataAvailable", False)),
        "saved": bool(_g("Saved", False)),
        "error": bool(_g("Error", False)),
        "error_step": int(_g("ErrorStep", 0) or 0),
        "status_id": sid,
        "status_text": COTRACE_STATUS_CODES.get(sid, f"UNKNOWN({sid})"),
        "recorder_state": rs,
        "recorder_state_name": COTRACE_RECORDER_STATES.get(rs, f"STATE_{rs}"),
        "output_file": str(_g("OutputFileName", "") or ""),
        "run_counter": int(_g("RunCounter", 0) or 0),
    }


def _handle_status(args: argparse.Namespace) -> dict[str, Any]:
    proj, _, target = _resolve_target_for_args(args)
    fam = _resolve_pvi_family_for_args(args, proj)
    return _read_agent_status(fam, target, args.agent, float(args.timeout or 30.0))


def _fetch_csv(args: argparse.Namespace, remote_name: str) -> Path | None:
    if not remote_name:
        return None
    dest_dir = Path(args.fetch_dir) if args.fetch_dir else (Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "br-plc" / "cotrace")
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / Path(remote_name).name

    if args.local_user_dir:
        src = Path(args.local_user_dir) / remote_name
        if not src.is_file():
            raise PlcError("READ_FAILED", f"CoTrace CSV not found at {src}")
        shutil.copy2(src, dest)
        return dest
    if args.ftp:
        import ftplib

        with ftplib.FTP(args.ftp, timeout=30.0) as ftp:
            ftp.login(args.ftp_user or "anonymous", args.ftp_password or "")
            if args.ftp_dir:
                ftp.cwd(args.ftp_dir)
            with open(dest, "wb") as fh:
                ftp.retrbinary(f"RETR {remote_name}", fh.write)
        return dest
    return None


def _handle_run(args: argparse.Namespace) -> dict[str, Any]:
    proj, _, target = _resolve_target_for_args(args)
    dps = [d.strip() for d in args.datapoints if d.strip()]
    if not (1 <= len(dps) <= 16):
        raise PlcError("USAGE", f"CoTrace supports 1..16 data points, got {len(dps)}")

    trig_code = 0
    if args.trigger:
        if not args.condition or args.condition not in COTRACE_TRIGGER_CONDITIONS:
            raise PlcError("USAGE", f"Invalid --condition; choose from {', '.join(COTRACE_TRIGGER_CONDITIONS)}")
        trig_code = COTRACE_TRIGGER_CONDITIONS[args.condition]

    agent = args.agent
    cfg_items: list[dict[str, Any]] = [
        {"var": f"{agent}.Cfg.TotalRecordingTime", "value": float(args.duration)},
        {"var": f"{agent}.Cfg.PlcSampleTime", "value": float(args.sample_time)},
        {"var": f"{agent}.Cfg.PvTaskClass", "value": int(args.task_class)},
        {"var": f"{agent}.Cfg.DataPointCount", "value": len(dps)},
        {"var": f"{agent}.Cfg.TriggerEnabled", "value": bool(args.trigger)},
        {"var": f"{agent}.Cfg.FileDevice", "value": args.file_device},
        {"var": f"{agent}.Cfg.FileName", "value": args.file_name or ""},
    ]
    for i, dp in enumerate(dps):
        cfg_items.append({"var": f"{agent}.Cfg.DataPoints[{i}]", "value": dp})
    if args.trigger:
        cfg_items.extend(
            [
                {"var": f"{agent}.Cfg.TriggerDataPoint", "value": args.trigger},
                {"var": f"{agent}.Cfg.TriggerCondition", "value": trig_code},
                {"var": f"{agent}.Cfg.TriggerThreshold", "value": float(args.threshold)},
                {"var": f"{agent}.Cfg.TriggerWindow", "value": float(args.window)},
            ]
        )

    for item in cfg_items + [{"var": f"{agent}.Cmd.Start"}, {"var": f"{agent}.Cmd.Reset"}]:
        check_write(target, item["var"])

    if not args.execute:
        return {
            "executed": False,
            "agent": agent,
            "target": target.ip,
            "data_points": dps,
            "duration": float(args.duration),
            "planned_writes": len(cfg_items) + 2,
        }

    fam = _resolve_pvi_family_for_args(args, proj)
    timeout = float(args.timeout or max(args.duration + 60.0, 90.0))
    _online_request(fam, "write", target, {"items": [{"var": f"{agent}.Cmd.Start", "value": False}], "execute": True}, 30.0)
    _online_request(fam, "write", target, {"items": cfg_items, "execute": True}, 30.0)
    _online_request(fam, "write", target, {"items": [{"var": f"{agent}.Cmd.Start", "value": True}], "execute": True}, 30.0)

    deadline = time.monotonic() + timeout
    status: dict[str, Any] = {}
    while time.monotonic() < deadline:
        status = _read_agent_status(fam, target, agent, 30.0)
        if status["error"]:
            raise PlcError("PVI_ERROR", f"CoTraceAgent error at step {status['error_step']}: {status['status_text']}", data=status)
        if status["done"]:
            break
        time.sleep(0.25)
    else:
        raise PlcError("PVI_TIMEOUT", f"CoTrace recording timed out after {timeout}s", data=status)

    out: dict[str, Any] = {"executed": True, "status": status}
    fetched = _fetch_csv(args, status.get("output_file", ""))
    if fetched is not None:
        out["fetched_csv"] = str(fetched)
        out["parsed"] = parse_cotrace_csv(fetched)
    return out


def _handle_parse(args: argparse.Namespace) -> dict[str, Any]:
    jsonl = Path(args.jsonl).expanduser().resolve() if args.jsonl else None
    return parse_cotrace_csv(Path(args.csv_path).expanduser().resolve(), jsonl_out=jsonl)


def register(subparsers: Any, common_parents: list[Any]) -> None:
    p_ct = subparsers.add_parser("cotrace", parents=common_parents, help="CoTrace high-speed recording extension")
    ct_sub = p_ct.add_subparsers(dest="_sub", metavar="SUBCOMMAND")

    p_st = ct_sub.add_parser("status", parents=common_parents, help="Read CoTraceAgent status")
    p_st.add_argument("--agent", default="gCoTraceAgent")
    p_st.set_defaults(_cmd="cotrace status", _timeout=30.0, _handler=_handle_status)

    p_run = ct_sub.add_parser("run", parents=common_parents, help="Configure and run CoTraceAgent recording")
    p_run.add_argument("datapoints", nargs="+", metavar="DP")
    p_run.add_argument("--duration", type=float, required=True)
    p_run.add_argument("--sample-time", type=float, default=0.0)
    p_run.add_argument("--task-class", type=int, default=1)
    p_run.add_argument("--trigger", default=None)
    p_run.add_argument("--condition", default=None)
    p_run.add_argument("--threshold", type=float, default=0.0)
    p_run.add_argument("--window", type=float, default=0.0)
    p_run.add_argument("--file-device", default="USER")
    p_run.add_argument("--file-name", default="")
    p_run.add_argument("--fetch-dir", default=None)
    fetch_grp = p_run.add_mutually_exclusive_group()
    fetch_grp.add_argument("--local-user-dir", default=None)
    fetch_grp.add_argument("--ftp", default=None)
    p_run.add_argument("--ftp-user", default="anonymous")
    p_run.add_argument("--ftp-password", default="")
    p_run.add_argument("--ftp-dir", default="")
    p_run.add_argument("--agent", default="gCoTraceAgent")
    p_run.add_argument("--execute", action="store_true", default=False)
    p_run.set_defaults(_cmd="cotrace run", _timeout=120.0, _handler=_handle_run)

    p_parse = ct_sub.add_parser("parse", parents=common_parents, help="Parse CoTraceDataSaveCsv CSV file")
    p_parse.add_argument("csv_path", metavar="CSV")
    p_parse.add_argument("--jsonl", default=None)
    p_parse.set_defaults(_cmd="cotrace parse", _timeout=30.0, _handler=_handle_parse)
