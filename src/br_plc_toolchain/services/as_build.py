"""Pure-Python Automation Studio build runner (replaces PowerShell Invoke-Build)."""

from __future__ import annotations

import hashlib
import locale
import os
import re
import subprocess
import time
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path
from typing import Any

from br_plc_toolchain.config import resolve_toolchain
from br_plc_toolchain.config.loader import REPO_ROOT

SUMMARY_PATTERN = re.compile(
    r"Build:\s+(\d+)\s+error\(s\),(?:\s+(\d+)\s+security risk\(s\),)?\s+(\d+)\s+warning\(s\)"
)
SUMMARY_LINE_PREFIX_PATTERN = re.compile(r"Build:\s+\d+\s+error\(s\)")
WARNING_WORD_PATTERN = re.compile(r"\bwarning\b", re.IGNORECASE)
ERROR_WORD_PATTERN = re.compile(r"\berror\b", re.IGNORECASE)
AS6_RUC_511_PATTERN = re.compile(r"error 511:Missing command line option '-C'", re.IGNORECASE)
RUC_CALL_LINE_PATTERN = re.compile(
    r"BR\.AS\.RUCPackageCreator\.exe,\s*Error\s*=\s*True\.\s*Call\s*=\s*BR\.AS\.RUCPackageCreator\.exe\s+(.+)$"
)
MAX_COLLECTED_LINES = 50
TAIL_LINE_COUNT = 40


def _decode_console_bytes(data: bytes) -> str:
    if not data:
        return ""
    for encoding in ("utf-8-sig", "utf-8"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            pass
    preferred = locale.getpreferredencoding(False) or "mbcs"
    return data.decode(preferred, errors="replace")


def parse_build_output(lines: list[str]) -> dict[str, Any]:
    summary_line: str | None = None
    errors: int | None = None
    security_risks: int | None = None
    warnings: int | None = None

    for line in reversed(lines):
        match = SUMMARY_PATTERN.search(line)
        if match:
            summary_line = line
            errors = int(match.group(1))
            security_risks = int(match.group(2)) if match.group(2) is not None else None
            warnings = int(match.group(3))
            break

    warning_lines = [
        line for line in lines
        if WARNING_WORD_PATTERN.search(line) and not SUMMARY_LINE_PREFIX_PATTERN.search(line)
    ]
    error_lines = [
        line for line in lines
        if ERROR_WORD_PATTERN.search(line) and not SUMMARY_LINE_PREFIX_PATTERN.search(line)
    ]
    return {
        "ok": errors == 0,
        "parsed_errors": errors,
        "parsed_security_risks": security_risks,
        "parsed_warnings": warnings,
        "summary": summary_line,
        "warning_lines": warning_lines[:MAX_COLLECTED_LINES],
        "error_lines": error_lines[:MAX_COLLECTED_LINES],
        "warning_lines_truncated": len(warning_lines) > MAX_COLLECTED_LINES,
        "error_lines_truncated": len(error_lines) > MAX_COLLECTED_LINES,
        "all_error_lines": error_lines,
        "output_tail": "\n".join(lines[-TAIL_LINE_COUNT:]),
    }


def resolve_as6_pc_any_hardware_id(build_exe: Path, automation_runtime: str = "AR000") -> str:
    default_id = "1A4000.00"
    try:
        as_root = build_exe.parent.parent
        pc_any_root = as_root / "AS" / "Hardware" / "Modules" / "PC_any"
        if pc_any_root.is_dir():
            hwx_files = sorted(
                (p for p in pc_any_root.rglob("PC_any.hwx") if p.is_file()),
                key=lambda p: str(p),
                reverse=True,
            )
            for hwx in hwx_files:
                tree = ET.parse(hwx)
                for elem in tree.iter():
                    local = elem.tag.split("}", 1)[-1]
                    if local == "Runtime" and elem.attrib.get("AutomationRuntime") == automation_runtime:
                        hw_id = str(elem.attrib.get("HardwareID") or "").strip()
                        if hw_id:
                            return hw_id
    except Exception:
        pass
    return default_id


def _invoke_as6_ruc_error_511_fallback(
    build_exe: Path,
    project_file: Path,
    config_name: str,
) -> dict[str, Any]:
    ruc_exe = build_exe.parent / "BR.AS.RUCPackageCreator.exe"
    if not ruc_exe.is_file():
        return {
            "ok": False,
            "reason": f"BR.AS.RUCPackageCreator.exe was not found next to BR.AS.Build.exe: {ruc_exe}",
        }

    project_dir = project_file.parent
    objects_config_dir = project_dir / "Temp" / "Objects" / config_name
    if not objects_config_dir.is_dir():
        return {
            "ok": False,
            "reason": f"Temp/Objects/{config_name} directory was not found: {objects_config_dir}",
        }

    build_logs = sorted(
        (p for p in objects_config_dir.rglob("Build.log") if p.is_file()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    raw_args: str | None = None
    source_build_log: str | None = None
    for candidate in build_logs:
        try:
            text = _decode_console_bytes(candidate.read_bytes())
        except OSError:
            continue
        matched = None
        for line in text.splitlines():
            m = RUC_CALL_LINE_PATTERN.search(line)
            if m:
                matched = m.group(1).strip()
        if matched:
            raw_args = matched
            source_build_log = str(candidate)
            break

    if not raw_args:
        return {
            "ok": False,
            "reason": "Could not locate failed BR.AS.RUCPackageCreator.exe invocation in Build.log.",
        }

    if not re.search(r'-S\s+"?AR000"?', raw_args, re.IGNORECASE) or not re.search(
        r'-RuntimeType\s+"?ARSim"?', raw_args, re.IGNORECASE
    ):
        return {
            "ok": False,
            "reason": "Failed RUC invocation is not an AR000/ARSim package; refusing automatic -C fallback.",
            "source_build_log": source_build_log,
        }

    if re.search(r"(?<!\S)-C(?!\S)", raw_args):
        return {
            "ok": False,
            "reason": "Failed RUC invocation already contained -C.",
            "source_build_log": source_build_log,
        }

    hardware_id = resolve_as6_pc_any_hardware_id(build_exe, automation_runtime="AR000")
    fallback_args = f'{raw_args} -C "{hardware_id}"'

    output_zip: str | None = None
    m_quoted = re.search(r'-o\s+"([^"]+)"', raw_args)
    if m_quoted:
        output_zip = m_quoted.group(1)
    else:
        m_plain = re.search(r"-o\s+(\S+)", raw_args)
        if m_plain:
            output_zip = m_plain.group(1)

    command_str = f'"{ruc_exe}" {fallback_args}'
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    proc = subprocess.run(
        command_str,
        cwd=str(project_dir),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        shell=False,
        creationflags=creationflags,
        timeout=120,
    )
    stdout_text = _decode_console_bytes(proc.stdout)
    stderr_text = _decode_console_bytes(proc.stderr)
    zip_valid = bool(output_zip and Path(output_zip).is_file() and Path(output_zip).stat().st_size > 0)
    fallback_ok = proc.returncode == 0 and zip_valid

    return {
        "ok": fallback_ok,
        "exit_code": proc.returncode,
        "hardware_id": hardware_id,
        "ruc_exe": str(ruc_exe),
        "arguments": fallback_args,
        "command": command_str,
        "output_zip": output_zip,
        "source_build_log": source_build_log,
        "stdout": stdout_text,
        "stderr": stderr_text,
        "reason": (
            None
            if fallback_ok
            else f"Fallback BR.AS.RUCPackageCreator.exe failed (exit_code={proc.returncode}, zip_valid={zip_valid})."
        ),
    }


def _kill_process_tree(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        try:
            os.kill(pid, 9)
        except OSError:
            pass


def build_as_project(
    *,
    project_path: str | Path,
    config: str,
    toolchain: str | None = None,
    toolchains_path: str | Path | None = None,
    build_ruc_package: bool = False,
    timeout_seconds: int = 300,
    operation_id: str | None = None,
    generated_dir: Path | None = None,
    repo_root: Path = REPO_ROOT,
    is_cancelled: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    resolved_tc = resolve_toolchain(toolchain or None, registry_path=toolchains_path)
    build_exe = Path(resolved_tc.build_exe)
    project = Path(project_path)
    if not project.is_absolute():
        project = repo_root / project

    if not build_exe.is_file():
        raise FileNotFoundError(f"BR.AS.Build.exe was not found: {build_exe}")
    if not project.is_file():
        raise FileNotFoundError(f"Project was not found: {project}")

    args = [str(project), "-c", config]
    if build_ruc_package:
        args.append("-buildRUCPackage")
    build_command = [str(build_exe), *args]

    op_id = operation_id or uuid.uuid4().hex
    logs_dir = (generated_dir or (repo_root / "var")) / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    project_slug = re.sub(r"[^A-Za-z0-9_.-]", "_", project.stem) or "project"
    project_hash = hashlib.sha256(str(project).lower().encode("utf-8")).hexdigest()[:8]
    safe_config = re.sub(r"[^A-Za-z0-9_.-]", "_", config) or "config"
    log_path = logs_dir / f"build_{project_slug}_{project_hash}_{safe_config}_{op_id}.log"

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    proc = subprocess.Popen(
        build_command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        creationflags=creationflags,
    )

    output_chunks: list[bytes] = []
    deadline = time.monotonic() + max(1, int(timeout_seconds))
    assert proc.stdout is not None
    # Drain output in a background thread so we can enforce timeout and cancellation cleanly.
    import threading

    def _drain() -> None:
        while True:
            chunk = proc.stdout.read(65536)
            if not chunk:
                break
            output_chunks.append(chunk)

    reader = threading.Thread(target=_drain, daemon=True)
    reader.start()

    while proc.poll() is None:
        if is_cancelled is not None and is_cancelled():
            _kill_process_tree(proc.pid)
            reader.join(timeout=2.0)
            raise RuntimeError(f"OPERATION_CANCELLED: build cancelled for {project}")
        if time.monotonic() >= deadline:
            _kill_process_tree(proc.pid)
            reader.join(timeout=2.0)
            raise TimeoutError(f"BR.AS.Build.exe timed out after {timeout_seconds}s")
        time.sleep(0.1)

    reader.join(timeout=5.0)
    exit_code = proc.returncode
    raw_text = _decode_console_bytes(b"".join(output_chunks))
    lines = [line.rstrip("\r") for line in raw_text.splitlines()]
    log_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")

    parsed = parse_build_output(lines)
    ok = parsed["ok"]
    errors = parsed["parsed_errors"]
    error_lines = list(parsed["error_lines"])
    report_warnings: list[str] = []
    ruc_fallback_used = False
    ruc_fallback_details: dict[str, Any] | None = None

    is_as6_ruc_511 = (
        (not ok)
        and build_ruc_package
        and resolved_tc.family == "AS6"
        and errors == 1
        and any(AS6_RUC_511_PATTERN.search(line) for line in parsed["all_error_lines"])
    )
    if is_as6_ruc_511:
        fallback = _invoke_as6_ruc_error_511_fallback(build_exe, project, config)
        ruc_fallback_details = {
            "ok": bool(fallback.get("ok")),
            "exit_code": fallback.get("exit_code"),
            "hardware_id": fallback.get("hardware_id"),
            "output_zip": fallback.get("output_zip"),
            "source_build_log": fallback.get("source_build_log"),
            "command": fallback.get("command"),
            "reason": fallback.get("reason"),
        }
        fallback_log_lines = [
            "",
            "--- AS6 RUC error 511 fallback ---",
            f"command: {fallback.get('command')}",
            f"exit_code: {fallback.get('exit_code')}",
            f"output_zip: {fallback.get('output_zip')}",
        ]
        if fallback.get("stdout"):
            fallback_log_lines.extend(str(fallback["stdout"]).splitlines())
        if fallback.get("stderr"):
            fallback_log_lines.extend(str(fallback["stderr"]).splitlines())
        with log_path.open("a", encoding="utf-8") as stream:
            stream.write("\n".join(fallback_log_lines) + "\n")

        if fallback.get("ok"):
            ok = True
            errors = 0
            error_lines = []
            ruc_fallback_used = True
            report_warnings.append(
                f"AS6 PC_any/AR000 RUC packaging failed with error 511 (missing -C); "
                f"automatically generated RUCPackage.zip via BR.AS.RUCPackageCreator.exe with -C {fallback.get('hardware_id')}."
            )
        elif fallback.get("reason"):
            report_warnings.append(
                f"AS6 RUC error 511 fallback attempted but failed: {fallback.get('reason')}"
            )

    report: dict[str, Any] = {
        "command": "Build",
        "ok": ok,
        "process_exit_code": exit_code,
        "parsed_errors": errors,
        "parsed_security_risks": parsed["parsed_security_risks"],
        "parsed_warnings": parsed["parsed_warnings"],
        "summary": parsed["summary"],
        "project": str(project),
        "config": config,
        "toolchain": resolved_tc.id,
        "toolchain_family": resolved_tc.family,
        "toolchain_version": resolved_tc.version,
        "build_ruc_package": bool(build_ruc_package),
        "build_command": build_command,
        "ruc_fallback_used": ruc_fallback_used,
        "log_path": str(log_path),
        "warning_lines": parsed["warning_lines"],
        "error_lines": error_lines,
        "warning_lines_truncated": parsed["warning_lines_truncated"],
        "error_lines_truncated": parsed["error_lines_truncated"],
        "output_tail": parsed["output_tail"],
    }
    if report_warnings:
        report["warnings"] = report_warnings
    if ruc_fallback_details is not None:
        report["ruc_fallback"] = ruc_fallback_details
    return report
