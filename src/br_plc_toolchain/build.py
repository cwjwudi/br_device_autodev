"""BR.AS.Build.exe runner, global build lock, diagnostic parsing, and AS6 511 remediation."""

from __future__ import annotations

import contextlib
import locale
import msvcrt
import os
import re
import subprocess
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Iterator

from br_plc_toolchain.errors import PlcError
from br_plc_toolchain.project import ProjectInfo, find_cpu_dir, normalize_as_version, ruc_package_path
from br_plc_toolchain.toolchain import resolve_build_exe

_SUMMARY_RE = re.compile(
    r"Build:\s+(\d+)\s+error\(s\),(?:\s+(\d+)\s+security risk\(s\),)?\s+(\d+)\s+warning\(s\)",
    re.IGNORECASE,
)
_DIAG_RE = re.compile(r"\b(error|warning)\b", re.IGNORECASE)
_ERR_511_RE = re.compile(r"error\s+511\s*:\s*Missing command line option\s+'-C'", re.IGNORECASE)
_RUC_CALL_RE = re.compile(
    r"BR\.AS\.RUCPackageCreator\.exe,\s*Error\s*=\s*True\.\s*Call\s*=\s*BR\.AS\.RUCPackageCreator\.exe\s+(.+)$"
)
_OUT_OPT_RE = re.compile(r'(?:^|\s)-o\s+(?:"([^"]+)"|(\S+))')


def state_dir() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "br-plc"
    base.mkdir(parents=True, exist_ok=True)
    return base


@contextlib.contextmanager
def build_lock(timeout: float = 60.0) -> Iterator[None]:
    lock_path = state_dir() / "build.lock"
    fh = open(lock_path, "a+b")
    fh.seek(0)
    if fh.tell() == 0 and lock_path.stat().st_size == 0:
        fh.write(b"0")
        fh.flush()
    deadline = time.monotonic() + max(timeout, 0.1)
    locked = False
    try:
        while True:
            try:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                locked = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise PlcError("BUILD_BUSY", "Another build is currently in progress", hint="Wait and retry")
                time.sleep(0.25)
        yield
    finally:
        if locked:
            try:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        fh.close()


def decode_output(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode(locale.getpreferredencoding(False) or "mbcs", errors="replace")


def parse_build_output(text: str) -> dict[str, Any]:
    errors: int | None = None
    warnings: int = 0
    security_risks: int = 0
    err_lines: list[str] = []
    warn_lines: list[str] = []

    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        m = _SUMMARY_RE.search(s)
        if m:
            errors = int(m.group(1))
            security_risks = int(m.group(2)) if m.group(2) is not None else 0
            warnings = int(m.group(3))
            continue
        dm = _DIAG_RE.search(s)
        if dm:
            if dm.group(1).lower() == "error":
                if len(err_lines) < 50:
                    err_lines.append(s)
            elif len(warn_lines) < 50:
                warn_lines.append(s)

    diagnostics = (err_lines + warn_lines)[:50]
    return {
        "errors": errors,
        "warnings": warnings,
        "security_risks": security_risks,
        "diagnostics": diagnostics,
    }


def should_remediate_511(family: str, ruc: bool, parsed: dict[str, Any]) -> bool:
    if family != "AS6" or not ruc or parsed.get("errors") != 1:
        return False
    return any(_ERR_511_RE.search(line) for line in parsed.get("diagnostics") or [])


def extract_ruc_creator_args(build_log_text: str) -> str | None:
    for line in build_log_text.splitlines():
        m = _RUC_CALL_RE.search(line)
        if m:
            raw_args = m.group(1).strip()
            if '-S "AR000"' in raw_args and '-RuntimeType "ARSim"' in raw_args and not re.search(r"(?:^|\s)-C(?:\s|$)", raw_args):
                return raw_args
    return None


def find_pc_any_hardware_id(as6_root: Path) -> str:
    modules_dir = as6_root / "AS" / "Hardware" / "Modules" / "PC_any"
    if modules_dir.is_dir():
        for hwx in sorted(modules_dir.rglob("PC_any.hwx")):
            try:
                root = ET.parse(hwx).getroot()
            except ET.ParseError:
                continue
            for elem in root.iter():
                local = elem.tag.rsplit("}", 1)[-1]
                if local == "Runtime" and elem.attrib.get("AutomationRuntime") == "AR000":
                    hw_id = elem.attrib.get("HardwareID", "").strip()
                    if hw_id:
                        return hw_id
    return "1A4000.00"


def _kill_tree(pid: int) -> None:
    subprocess.run(
        ["taskkill", "/PID", str(pid), "/T", "/F"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _run_process(cmd: list[str] | str, *, cwd: Path, timeout: float) -> tuple[int, str, bool]:
    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    chunks: list[bytes] = []

    def _reader() -> None:
        assert proc.stdout is not None
        while True:
            data = proc.stdout.read(8192)
            if not data:
                break
            chunks.append(data)

    t = threading.Thread(target=_reader, daemon=True)
    t.start()
    timed_out = False
    try:
        rc = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_tree(proc.pid)
        rc = -1
    t.join(timeout=5.0)
    return rc, decode_output(b"".join(chunks)), timed_out


def _try_remediate_511(project: ProjectInfo, config: str, build_exe: Path) -> tuple[bool, str]:
    obj_dir = project.root / "Temp" / "Objects" / config
    if not obj_dir.is_dir():
        return False, "Temp/Objects directory not found"
    logs = sorted(obj_dir.rglob("Build.log"), key=lambda p: p.stat().st_mtime, reverse=True)
    raw_args: str | None = None
    for log_file in logs:
        text = decode_output(log_file.read_bytes())
        raw_args = extract_ruc_creator_args(text)
        if raw_args:
            break
    if not raw_args:
        return False, "No matching BR.AS.RUCPackageCreator.exe call found in Build.log"

    creator = build_exe.parent / "BR.AS.RUCPackageCreator.exe"
    if not creator.is_file():
        return False, f"BR.AS.RUCPackageCreator.exe not found at {creator}"

    hw_id = find_pc_any_hardware_id(build_exe.parent.parent)
    cmd_str = f'"{creator}" {raw_args} -C "{hw_id}"'
    rc, out, timed_out = _run_process(cmd_str, cwd=project.root, timeout=120.0)
    if timed_out or rc != 0:
        return False, f"RUCPackageCreator remediation failed (rc={rc}): {out[-300:]}"

    om = _OUT_OPT_RE.search(raw_args)
    if om:
        zip_path = Path(om.group(1) or om.group(2))
        if not zip_path.is_absolute():
            zip_path = project.root / zip_path
        if not zip_path.is_file() or zip_path.stat().st_size == 0:
            return False, f"Expected RUC zip missing or empty: {zip_path}"
    return True, f"AS6 error 511 remediated via BR.AS.RUCPackageCreator.exe -C \"{hw_id}\""


def run_build(
    project: ProjectInfo,
    config: str,
    *,
    rebuild: bool = False,
    ruc: bool = False,
    sim: bool = False,
    as_version: str | None = None,
    timeout: float = 900.0,
) -> dict[str, Any]:
    cfg_as_ver = project.raw_config.get("as_version")
    if cfg_as_ver is not None and not isinstance(cfg_as_ver, str):
        raise PlcError(
            "USAGE",
            f"Invalid 'as_version' in br-auto-dev.json: expected a string like '4.10', got {type(cfg_as_ver).__name__} ({cfg_as_ver!r})",
        )
    cli_as_ver = as_version.strip() if isinstance(as_version, str) and as_version.strip() else None
    cfg_ver = cfg_as_ver.strip() if isinstance(cfg_as_ver, str) and cfg_as_ver.strip() else None
    target_ver = cli_as_ver or cfg_ver or project.as_version
    build_exe = resolve_build_exe(project.pvi_family, target_ver, project_version=project.as_version)
    resolved_as_ver = normalize_as_version(target_ver) if target_ver else None
    cpu = find_cpu_dir(project.root, config)

    cmd = [str(build_exe), str(project.apj), "-c", config]
    if rebuild:
        cmd.extend(["-buildMode", "Rebuild"])
    if sim:
        cmd.append("-simulation")
    if ruc:
        cmd.append("-buildRUCPackage")

    t0 = time.monotonic()
    with build_lock(timeout=min(timeout, 60.0)):
        rc, output, timed_out = _run_process(cmd, cwd=project.root, timeout=timeout)

    log_dir = project.root / "Temp" / "plc-cli"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"build-{config}.log"
    log_path.write_text(output, encoding="utf-8")

    parsed = parse_build_output(output)
    extra_warnings: list[str] = []

    if not timed_out and should_remediate_511(project.family, ruc, parsed):
        ok511, msg511 = _try_remediate_511(project, config, build_exe)
        if ok511:
            parsed["errors"] = 0
            extra_warnings.append(msg511)
        else:
            extra_warnings.append(f"AS6 511 remediation skipped/failed: {msg511}")

    duration_s = round(time.monotonic() - t0, 2)
    err_count = parsed["errors"] if parsed["errors"] is not None else (0 if rc in (0, 1) and not timed_out else 1)
    result: dict[str, Any] = {
        "config": config,
        "cpu": cpu,
        "as_version": resolved_as_ver,
        "build_exe": str(build_exe),
        "errors": err_count,
        "warnings": parsed["warnings"],
        "security_risks": parsed["security_risks"],
        "diagnostics": parsed["diagnostics"],
        "log": str(log_path),
        "duration_s": duration_s,
    }
    if ruc:
        ruc_path = ruc_package_path(project.root, config, cpu)
        result["ruc"] = str(ruc_path) if ruc_path.is_file() else None
    if extra_warnings:
        result["_warnings"] = extra_warnings

    if timed_out:
        raise PlcError("BUILD_FAILED", f"Build timed out after {timeout}s", data=result)
    if err_count > 0:
        raise PlcError("BUILD_FAILED", f"Build failed with {err_count} error(s)", data=result)
    if ruc and not result.get("ruc"):
        raise PlcError("RUC_NOT_FOUND", "Build succeeded but RUCPackage.zip was not generated", data=result)
    return result
