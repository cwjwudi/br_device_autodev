"""PVITransfer.exe PIL runner, log parser, and target probe."""

from __future__ import annotations

import os
import re
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Sequence

from br_plc_toolchain.errors import PlcError
from br_plc_toolchain.toolchain import discover_toolchain

_SUCCESS_RE = re.compile(r"PROCESS FINISHED \(SUCCESS\)|Transfer .* SUCCESSFUL")
_FAILURE_RE = re.compile(r"PROCESS FINISHED \((?:FAILURE|ERROR)\)|Transfer .* (?:FAILED|ERROR)")


def _pil_job_dir() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "br-plc" / "pil" / uuid.uuid4().hex
    base.mkdir(parents=True, exist_ok=True)
    return base


def _kill_tree(proc: subprocess.Popen[Any]) -> None:
    subprocess.run(
        ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        pass


def _read_log_lines(log_path: Path) -> list[str]:
    if not log_path.is_file():
        return []
    try:
        raw = log_path.read_bytes()
    except OSError:
        return []
    return raw.decode("mbcs", errors="replace").splitlines()


def _check_markers(lines: list[str]) -> str | None:
    text = "\n".join(lines)
    if _FAILURE_RE.search(text):
        return "failure"
    if _SUCCESS_RE.search(text):
        return "success"
    return None


def connection_line(ip: str, port: int = 11169, wt: int = 10) -> str:
    return f'Connection "/IF=tcpip", "/IP={ip} /COMT=2500 /AM=* /PT={port}", "WT={wt}"'


def run(
    pil: Sequence[str] | Path,
    *,
    pvi_family: int = 6,
    cwd: Path | None = None,
    extra_args: str = "",
    timeout: float = 60.0,
    exe_override: str | Path | None = None,
    initial_wait_max: float = 10.0,
    grace_success: float = 2.0,
    grace_failure: float = 0.5,
) -> dict[str, Any]:
    if exe_override is not None:
        exe = Path(exe_override)
    else:
        tc = discover_toolchain(pvi_family)
        if not tc.pvitransfer_exe:
            raise PlcError("TOOLCHAIN_NOT_FOUND", f"PVITransfer.exe not found for PVI{pvi_family}")
        exe = Path(tc.pvitransfer_exe)

    job_dir = _pil_job_dir()
    log_path = job_dir / "job.log"
    if isinstance(pil, Path):
        pil_path = pil.resolve()
        run_cwd = cwd or pil_path.parent
    else:
        pil_path = job_dir / "job.pil"
        content = "\r\n".join(pil) + "\r\n"
        pil_path.write_bytes(content.encode("mbcs", errors="replace"))
        run_cwd = cwd or job_dir

    cmd = f'"{exe}" -silent -{pil_path} -{log_path}'
    if extra_args:
        cmd = f"{cmd} {extra_args}"

    t0 = time.monotonic()
    deadline = t0 + max(timeout, 1.0)
    proc = subprocess.Popen(
        cmd,
        cwd=str(run_cwd),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )

    first_wait = min(initial_wait_max, max(timeout / 2.0, 0.1))
    try:
        rc = proc.wait(timeout=first_wait)
        lines = _read_log_lines(log_path)
        marker = _check_markers(lines)
        completion = marker if marker else ("success" if rc == 0 else "failure")
        return {"exit_code": rc, "lines": lines, "log_path": str(log_path), "completion": completion}
    except subprocess.TimeoutExpired:
        pass

    completion = "timeout"
    lines: list[str] = []
    while time.monotonic() < deadline:
        rc_poll = proc.poll()
        lines = _read_log_lines(log_path)
        marker = _check_markers(lines)
        if rc_poll is not None:
            completion = marker if marker else ("success" if rc_poll == 0 else "failure")
            return {"exit_code": rc_poll, "lines": lines, "log_path": str(log_path), "completion": completion}
        if marker == "success":
            try:
                rc_done = proc.wait(timeout=grace_success)
            except subprocess.TimeoutExpired:
                _kill_tree(proc)
                rc_done = 0
            lines = _read_log_lines(log_path)
            return {"exit_code": rc_done, "lines": lines, "log_path": str(log_path), "completion": "success"}
        if marker == "failure":
            try:
                rc_done = proc.wait(timeout=grace_failure)
            except subprocess.TimeoutExpired:
                _kill_tree(proc)
                rc_done = 1
            lines = _read_log_lines(log_path)
            return {"exit_code": rc_done, "lines": lines, "log_path": str(log_path), "completion": "failure"}
        time.sleep(0.5)

    _kill_tree(proc)
    lines = _read_log_lines(log_path)
    return {"exit_code": -1, "lines": lines, "log_path": str(log_path), "completion": "timeout"}


def command_value(lines: list[str], command: str) -> str | None:
    header_re = re.compile(rf"^\d+:\s+{re.escape(command)}\s*$")
    ok_line = f"{command} SUCCESSFUL"
    for idx, line in enumerate(lines):
        if header_re.match(line.strip()):
            for nxt in lines[idx + 1 :]:
                s = nxt.strip()
                if not s:
                    continue
                if s == ok_line or re.match(r"^\d+:\s+", s):
                    return None
                return s
    return None


def probe(
    ip: str,
    port: int = 11169,
    pvi_family: int = 6,
    *,
    wt: int = 10,
    timeout: float | None = None,
) -> dict[str, Any]:
    pil_lines = [
        connection_line(ip, port=port, wt=wt),
        "CurrentConnection",
        "CPUType",
        "SSWVersion",
        "OnErrorResume",
        "PLCStatus",
        "ClearError",
    ]
    eff_timeout = float(timeout if timeout is not None else wt + 10)
    res = run(pil_lines, pvi_family=pvi_family, timeout=eff_timeout)
    if res["completion"] == "timeout":
        raise PlcError(
            "PVITRANSFER_TIMEOUT",
            f"PVITransfer probe timed out for {ip}:{port}",
            data={"log": res["log_path"]},
        )
    if res["completion"] != "success":
        raise PlcError(
            "PVITRANSFER_FAILED",
            f"PVITransfer probe failed for {ip}:{port}",
            data={"log": res["log_path"], "lines": res["lines"][-10:]},
        )
    lines = res["lines"]
    return {
        "cpu_type": command_value(lines, "CPUType"),
        "ar_version": command_value(lines, "SSWVersion"),
        "plc_status": command_value(lines, "PLCStatus"),
        "log": res["log_path"],
    }
