"""PLC Logger reading via PVITransfer and .csvx parsing."""

from __future__ import annotations

import os
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from br_plc_toolchain import pvitransfer
from br_plc_toolchain.errors import PlcError
from br_plc_toolchain.policy import check_logger_module
from br_plc_toolchain.project import TargetInfo

DEFAULT_MODULES = ("$arlogsys", "$arlogusr")
_MODULE_TYPES = {
    "$arlogsys": "System",
    "$arlogusr": "User",
    "$motion": "Motion",
    "$fieldbus": "Fieldbus",
}
_SEV_MAP = {
    "info": "info",
    "information": "info",
    "success": "info",
    "notice": "info",
    "debug": "info",
    "warning": "warning",
    "error": "error",
    "fatal": "error",
}


def module_type_for(name: str) -> str:
    return _MODULE_TYPES.get(name.lower(), "Named")


def normalize_severity(raw: str, warnings: list[str] | None = None) -> str:
    key = raw.strip().lower()
    if key in _SEV_MAP:
        return _SEV_MAP[key]
    if warnings is not None and raw.strip():
        msg = f"Unknown logger severity {raw!r} mapped to 'info'"
        if msg not in warnings:
            warnings.append(msg)
    return "info"


def split_csvx_row(line: str) -> list[str]:
    """Split a semicolon-delimited .csvx row where quoted values may contain unescaped quotes."""
    fields: list[str] = []
    n = len(line)
    i = 0
    while i <= n:
        if i == n:
            if fields:
                fields.append("")
            break
        if line[i] == '"':
            i += 1
            start = i
            end = n
            while i < n:
                if line[i] == '"' and (i + 1 == n or line[i + 1] == ";"):
                    end = i
                    i += 1
                    break
                i += 1
            fields.append(line[start:end])
            if i < n and line[i] == ";":
                i += 1
                if i == n:
                    fields.append("")
                    break
            elif i >= n:
                break
        else:
            sep = line.find(";", i)
            if sep == -1:
                fields.append(line[i:])
                break
            fields.append(line[i:sep])
            i = sep + 1
            if i == n:
                fields.append("")
                break
    return fields


def parse_csvx(text: str, module_name: str, warnings: list[str] | None = None) -> list[dict[str, Any]]:
    lines = text.splitlines()
    header: list[str] | None = None
    start_idx = 0
    for idx, line in enumerate(lines):
        if idx == 0 and line.startswith("Origin="):
            continue
        if ";" in line:
            header = [h.strip() for h in split_csvx_row(line)]
            start_idx = idx + 1
            break
    if not header:
        return []

    col_idx = {h: i for i, h in enumerate(header)}

    def _col(row: list[str], name: str) -> str:
        idx = col_idx.get(name)
        return row[idx].strip() if idx is not None and idx < len(row) else ""

    entries: list[dict[str, Any]] = []
    for line in lines[start_idx:]:
        if not line.strip():
            continue
        row = split_csvx_row(line)
        raw_sev = _col(row, "Severity")
        text_val = _col(row, "ASCII Data") or _col(row, "Description")
        entries.append(
            {
                "time": _col(row, "Time"),
                "severity": normalize_severity(raw_sev, warnings),
                "raw_severity": raw_sev,
                "module": _col(row, "Logbook") or module_name,
                "id": _col(row, "ID"),
                "entered_by": _col(row, "Entered by"),
                "text": text_val,
                "record_id": _col(row, "RecordID"),
            }
        )
    return entries


def read_logger(
    target: TargetInfo,
    pvi_family: int,
    *,
    modules: list[str] | None = None,
    level: str | None = None,
    count: int = 50,
    timeout: float = 120.0,
) -> dict[str, Any]:
    mod_list = list(modules) if modules else list(DEFAULT_MODULES)
    for m in mod_list:
        check_logger_module(m)

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    out_dir = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "br-plc" / "logger" / stamp
    out_dir.mkdir(parents=True, exist_ok=True)

    pil_lines = [pvitransfer.connection_line(target.ip, port=target.port, wt=30), "OnErrorResume"]
    out_files: dict[str, Path] = {}
    for m in mod_list:
        safe_fn = re.sub(r"[^A-Za-z0-9_.-]+", "_", m) + ".csvx"
        fp = out_dir / safe_fn
        out_files[m] = fp
        pil_lines.append(f'Logger "{module_type_for(m)}", "{m}", ".csvx", "{fp}", "en"')
    pil_lines.append("ClearError")

    res = pvitransfer.run(pil_lines, pvi_family=pvi_family, timeout=timeout)
    if res["completion"] == "timeout":
        raise PlcError("PVITRANSFER_TIMEOUT", f"Logger read timed out for {target.ip}", data={"log": res["log_path"]})

    warnings: list[str] = []
    mod_status: dict[str, Any] = {}
    all_entries: list[dict[str, Any]] = []
    any_ok = False

    for m in mod_list:
        fp = out_files[m]
        if fp.is_file() and fp.stat().st_size > 0:
            raw = fp.read_bytes()
            try:
                txt = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                txt = raw.decode("mbcs", errors="replace")
            parsed = parse_csvx(txt, m, warnings)
            all_entries.extend(parsed)
            mod_status[m] = {"ok": True, "count": len(parsed), "file": str(fp)}
            any_ok = True
        else:
            mod_status[m] = {"ok": False, "error": f"Failed to export logger module '{m}'"}

    if not any_ok:
        raise PlcError(
            "PVITRANSFER_FAILED",
            f"Failed to read any logger module from {target.ip}",
            data={"modules": mod_status, "log": res["log_path"]},
        )

    if level:
        lvl = level.lower()
        all_entries = [e for e in all_entries if e["severity"] == lvl]

    all_entries.sort(key=lambda e: (e["time"], e["record_id"]), reverse=True)
    limited = all_entries[: max(count, 0)]

    out: dict[str, Any] = {
        "target": target.ip,
        "modules": mod_status,
        "total": len(all_entries),
        "entries": limited,
        "log": res["log_path"],
    }
    if warnings:
        out["_warnings"] = warnings
    return out
