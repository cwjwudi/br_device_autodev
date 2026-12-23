"""ARsim installation, launch, stop, and status management."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import json
import os
import shutil
import socket
import struct
import subprocess
import time
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from br_plc_toolchain import pvitransfer
from br_plc_toolchain.errors import PlcError
from br_plc_toolchain.policy import check_sim, is_simulation_package
from br_plc_toolchain.project import ProjectInfo, TargetInfo, find_cpu_dir, ruc_package_path

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
AF_INET = 2
TCP_TABLE_OWNER_PID_LISTENER = 3
ERROR_INSUFFICIENT_BUFFER = 122


class _MibTcpRowOwnerPid(ctypes.Structure):
    _fields_ = [
        ("dwState", ctypes.wintypes.DWORD),
        ("dwLocalAddr", ctypes.wintypes.DWORD),
        ("dwLocalPort", ctypes.wintypes.DWORD),
        ("dwRemoteAddr", ctypes.wintypes.DWORD),
        ("dwRemotePort", ctypes.wintypes.DWORD),
        ("dwOwningPid", ctypes.wintypes.DWORD),
    ]


def sim_state_dir() -> Path:
    d = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "br-plc" / "sim"
    d.mkdir(parents=True, exist_ok=True)
    return d


def record_path_for(ip: str, state_dir: Path | None = None) -> Path:
    return (state_dir or sim_state_dir()) / f"{ip}.json"


def norm_exe(path: str | Path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def query_process_image(pid: int) -> str | None:
    if pid <= 0 or not hasattr(ctypes, "windll"):
        return None
    k32 = ctypes.windll.kernel32
    handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return None
    try:
        size = ctypes.c_ulong(32768)
        buf = ctypes.create_unicode_buffer(size.value)
        ok = k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size))
        return buf.value if ok else None
    finally:
        k32.CloseHandle(handle)


def is_port_listening(ip: str, port: int = 11169, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


def list_tcp_listeners(port: int) -> list[tuple[str, int]] | None:
    """Return IPv4 TCP listeners on `port` as `(local_ip, pid)` pairs, or None on failure."""
    if not hasattr(ctypes, "windll"):
        return None
    try:
        iphlpapi = ctypes.windll.iphlpapi
        size = ctypes.wintypes.DWORD(0)
        for _ in range(3):
            buf = ctypes.create_string_buffer(size.value) if size.value else None
            ret = iphlpapi.GetExtendedTcpTable(
                buf,
                ctypes.byref(size),
                False,
                AF_INET,
                TCP_TABLE_OWNER_PID_LISTENER,
                0,
            )
            if ret == ERROR_INSUFFICIENT_BUFFER:
                continue
            if ret != 0 or buf is None:
                return None
            count = ctypes.c_uint32.from_buffer(buf, 0).value
            row_size = ctypes.sizeof(_MibTcpRowOwnerPid)
            offset = ctypes.sizeof(ctypes.c_uint32)
            if offset + count * row_size > len(buf):
                return None
            rows = (_MibTcpRowOwnerPid * count).from_buffer(buf, offset)
            listeners: list[tuple[str, int]] = []
            for row in rows:
                local_port = socket.ntohs(row.dwLocalPort & 0xFFFF)
                if local_port == port:
                    local_ip = socket.inet_ntoa(struct.pack("=I", row.dwLocalAddr))
                    listeners.append((local_ip, int(row.dwOwningPid)))
            return listeners
    except (OSError, AttributeError, ValueError, ctypes.ArgumentError):
        return None
    return None


def _format_listener(addr: str, port: int, pid: int) -> tuple[str, dict[str, Any]]:
    image = query_process_image(pid) if pid > 0 else None
    entry: dict[str, Any] = {"local_ip": addr, "local_port": port, "pid": pid}
    if image:
        entry["exe"] = image
        label = f"{addr}:{port}, PID {pid}, {image}"
    elif pid > 0:
        label = f"{addr}:{port}, PID {pid}"
    else:
        label = f"{addr}:{port}"
    return label, entry


def _occupied_port_error(project: ProjectInfo, target: TargetInfo) -> PlcError:
    try:
        listeners = list_tcp_listeners(target.port)
    except (OSError, RuntimeError, ValueError, AttributeError, ctypes.ArgumentError):
        listeners = None

    wildcard: list[tuple[str, int]] = []
    exact: list[tuple[str, int]] = []
    if listeners:
        seen: set[tuple[str, int]] = set()
        for addr, pid in listeners:
            key = (addr, pid)
            if key in seen:
                continue
            seen.add(key)
            if addr == "0.0.0.0":
                wildcard.append(key)
            elif addr == target.ip:
                exact.append(key)

    relevant = wildcard + exact
    labels: list[str] = []
    entries: list[dict[str, Any]] = []
    for addr, pid in relevant:
        label, entry = _format_listener(addr, target.port, pid)
        labels.append(label)
        entries.append(entry)

    data = {"listeners": entries} if entries else None

    if wildcard:
        wildcard_desc = "; ".join(labels[: len(wildcard)])
        exact_desc = "; ".join(labels[len(wildcard) :])
        if exact_desc:
            msg = f"{target.ip}:{target.port} is already in use (wildcard listener {wildcard_desc}; {exact_desc})"
        else:
            msg = f"{target.ip}:{target.port} is already in use (wildcard listener {wildcard_desc})"
        if project.family == "AS4":
            hint = (
                f"Wildcard listener ({wildcard_desc}) covers all 127.x addresses under the current port probe; "
                "changing Hardware.hw (SimulationIPAddress; for PC_any: IF3 InternetAddress) or the loopback IP "
                "will not bypass it. Stop that external process manually first"
            )
        else:
            hint = (
                f"Wildcard listener ({wildcard_desc}) covers all 127.x addresses under the current port probe; "
                "changing the loopback IP will not bypass it. Stop that external process manually first"
            )
        if exact_desc:
            hint += f" (also bound: {exact_desc})"
        return PlcError("SIM_IP_OCCUPIED", msg, hint=hint, data=data)

    owner_suffix = f" ({'; '.join(labels)})" if labels else ""
    if project.family == "AS4":
        hint = (
            f"Stop the conflicting process{owner_suffix}, or change Hardware.hw "
            "(SimulationIPAddress; for PC_any: IF3 InternetAddress) and target IP, then rebuild"
        )
    else:
        hint = f"Choose another 127.x IP or stop the conflicting process manually{owner_suffix}"
    return PlcError(
        "SIM_IP_OCCUPIED",
        f"{target.ip}:{target.port} is already in use by another process",
        hint=hint,
        data=data,
    )


def _kill_pid_tree(pid: int) -> None:
    subprocess.run(
        ["taskkill", "/PID", str(pid), "/T", "/F"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _read_ruc_package_info(zip_path: Path) -> dict[str, Any]:
    try:
        with zipfile.ZipFile(zip_path) as zf:
            xml_name = next((n for n in zf.namelist() if n.lower().endswith("projectinformation.xml")), None)
            if not xml_name:
                return {}
            root = ET.fromstring(zf.read(xml_name))
    except (OSError, zipfile.BadZipFile, ET.ParseError) as exc:
        raise PlcError("RUC_NOT_FOUND", f"Failed to read RUC package {zip_path}: {exc}") from exc

    def _get(tag: str) -> str:
        el = root.find(tag)
        return (el.text or "").strip() if el is not None else ""

    info: dict[str, Any] = {
        "configuration_id": _get("ConfigurationID"),
        "config_version": _get("ConfigVersion"),
        "cpu_type": _get("CPUType"),
        "compatible_cpu_code": _get("CompatibleCpuCode"),
        "order_number": _get("OrderNumber"),
        "runtime_type": _get("RuntimeType"),
        "ar_version": _get("ARVersion"),
    }
    info["is_simulation"] = is_simulation_package(info)
    return info


def _load_record(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _is_owned_alive(rec: dict[str, Any], image_fn=query_process_image) -> tuple[bool, str | None]:
    pid = int(rec.get("pid") or 0)
    exe = str(rec.get("exe") or "")
    actual = image_fn(pid)
    if actual is None:
        return False, None
    return norm_exe(actual) == norm_exe(exe), actual


def _read_file_tail(path: Path, max_lines: int = 20) -> list[str]:
    if not path.is_file():
        return []
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()[-max_lines:]
    except OSError:
        return []


def _read_ar000_log_tail(runtime_dir: Path, max_lines: int = 20) -> list[str]:
    for rel in ("AR000log.txt", "ar000log.txt", r"USER\AR000log.txt"):
        tail = _read_file_tail(runtime_dir / rel, max_lines=max_lines)
        if tail:
            return tail
    return []


def _summarize_runtime_dir(runtime_dir: Path, max_entries: int = 30) -> list[str]:
    if not runtime_dir.is_dir():
        return []
    entries: list[str] = []
    try:
        top_items = sorted(runtime_dir.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []
    for item in top_items:
        if item.is_dir():
            try:
                children = sorted(item.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                entries.append(f"{item.name}/")
                continue
            if not children:
                entries.append(f"{item.name}/")
            else:
                for child in children:
                    suffix = "/" if child.is_dir() else ""
                    entries.append(f"{item.name}/{child.name}{suffix}")
        else:
            entries.append(item.name)
    if len(entries) > max_entries:
        extra = len(entries) - max_entries
        return entries[:max_entries] + [f"... (+{extra} more)"]
    return entries


def sim_stop(
    ip: str,
    *,
    port: int = 11169,
    state_dir: Path | None = None,
    image_fn=query_process_image,
    kill_fn=_kill_pid_tree,
    port_fn=is_port_listening,
) -> dict[str, Any]:
    rec_path = record_path_for(ip, state_dir)
    rec = _load_record(rec_path)
    if rec is None:
        return {"ip": ip, "stopped": False, "message": f"No managed ARsim instance recorded for {ip}"}

    pid = int(rec.get("pid") or 0)
    matched, actual = _is_owned_alive(rec, image_fn=image_fn)
    if actual is not None and not matched:
        raise PlcError(
            "POLICY_DENIED",
            f"PID {pid} image ({actual}) does not match recorded ARsim ({rec.get('exe')}); refusing to stop",
        )
    if matched:
        kill_fn(pid)
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and port_fn(ip, port, 0.3):
            time.sleep(0.25)

    try:
        rec_path.unlink(missing_ok=True)
    except OSError:
        pass
    return {"ip": ip, "pid": pid, "stopped": matched, "listening": port_fn(ip, port, 0.3)}


def sim_status(
    *,
    state_dir: Path | None = None,
    image_fn=query_process_image,
    port_fn=is_port_listening,
) -> dict[str, Any]:
    sdir = state_dir or sim_state_dir()
    instances: list[dict[str, Any]] = []
    cleaned = 0
    for rec_path in sorted(sdir.glob("*.json")):
        rec = _load_record(rec_path)
        if rec is None:
            rec_path.unlink(missing_ok=True)
            cleaned += 1
            continue
        matched, _ = _is_owned_alive(rec, image_fn=image_fn)
        if not matched:
            rec_path.unlink(missing_ok=True)
            cleaned += 1
            continue
        ip = str(rec.get("ip") or rec_path.stem)
        instances.append(
            {
                "ip": ip,
                "pid": int(rec.get("pid") or 0),
                "family": rec.get("family"),
                "project": rec.get("project"),
                "config": rec.get("config"),
                "started": rec.get("started"),
                "alive": True,
                "listening": port_fn(ip, 11169, 0.3),
            }
        )
    return {"instances": instances, "cleaned": cleaned}


def sim_start(
    project: ProjectInfo,
    config: str,
    target: TargetInfo,
    *,
    foreground: bool = False,
    timeout: float = 180.0,
) -> dict[str, Any]:
    cpu = find_cpu_dir(project.root, config)
    ruc_path = ruc_package_path(project.root, config, cpu)
    check_sim(target, project, config, ruc_path=ruc_path)
    if not ruc_path.is_file():
        raise PlcError(
            "RUC_NOT_FOUND",
            f"RUC package not found: {ruc_path}",
            hint="Run `plc-cli build --sim --ruc` first",
        )
    pkg_info = _read_ruc_package_info(ruc_path)
    if not pkg_info.get("is_simulation"):
        raise PlcError("POLICY_DENIED", "RUC package is not a simulation package", hint="Rebuild with `--sim --ruc`")

    # Handle occupied port
    if is_port_listening(target.ip, target.port, 0.5):
        rec = _load_record(record_path_for(target.ip))
        if rec is not None and _is_owned_alive(rec)[0]:
            sim_stop(target.ip, port=target.port)
        else:
            raise _occupied_port_error(project, target)

    install_dir = project.root / "Temp" / "Simulation" / "plc-cli" / target.ip
    marker_path = install_dir / "plc-cli-sim.json"
    if install_dir.exists():
        if not marker_path.is_file():
            raise PlcError("USAGE", f"Refusing to overwrite unmanaged simulation directory: {install_dir}")
        shutil.rmtree(install_dir)

    runtime_dir = install_dir / "runtime"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    # Claim the directory before provisioning so a failed start can be retried.
    marker_path.write_text(
        json.dumps({"ip": target.ip, "project": str(project.root), "config": config, "state": "provisioning"}, indent=2),
        encoding="utf-8",
    )

    if project.family == "AS6":
        pil = [f'OfflineCommissioning "{ruc_path}", "ARSim", "", "DestinationDirectory=\'{runtime_dir}\'", "Start=0"']
    else:
        pil = [f'CreateARsimStructure "{ruc_path}", "{runtime_dir}", "Start=0"']

    res = pvitransfer.run(pil, pvi_family=project.pvi_family, timeout=min(timeout, 120.0))
    loader_exe = runtime_dir / "ar000loader.exe"
    if res["completion"] != "success" or not loader_exe.is_file():
        raise PlcError(
            "PVITRANSFER_FAILED",
            f"Failed to provision ARsim runtime in {runtime_dir}",
            data={"log": res["log_path"], "lines": res["lines"][-10:]},
        )

    # AS4 ar000loader.exe (1.0.0.1) ignores -simulationIP= and binds the IP compiled from Hardware.hw.
    cmd = [str(loader_exe), "-s"]
    if project.family == "AS6":
        cmd.append(f"-simulationIP={target.ip}")
    warnings: list[str] = []
    loader_log_path = runtime_dir / "loader.log"
    flags = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB
    log_fh = open(loader_log_path, "wb")
    try:
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(runtime_dir),
                stdin=subprocess.DEVNULL,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                close_fds=True,
                creationflags=flags,
            )
        except OSError:
            proc = subprocess.Popen(
                cmd,
                cwd=str(runtime_dir),
                stdin=subprocess.DEVNULL,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                close_fds=True,
                creationflags=CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP,
            )
            warnings.append("ARsim started without CREATE_BREAKAWAY_FROM_JOB; it follows the current shell")
    finally:
        log_fh.close()

    t_start = time.monotonic()
    deadline = t_start + max(timeout, 10.0)
    ready = False
    exit_code: int | None = None
    while time.monotonic() < deadline:
        if is_port_listening(target.ip, target.port, 0.5):
            ready = True
            break
        rc = proc.poll()
        if rc is not None:
            exit_code = rc
            break
        time.sleep(0.5)
    elapsed = time.monotonic() - t_start

    if not ready:
        if exit_code is None:
            exit_code = proc.poll()
        _kill_pid_tree(proc.pid)
        tail = _read_ar000_log_tail(runtime_dir)
        loader_tail = _read_file_tail(loader_log_path)
        runtime_files = _summarize_runtime_dir(runtime_dir)
        diag_data: dict[str, Any] = {
            "elapsed_s": round(elapsed, 2),
            "log_tail": tail,
            "loader_log": str(loader_log_path),
            "loader_log_tail": loader_tail,
            "runtime_files": runtime_files,
        }
        if exit_code is not None:
            diag_data["exit_code"] = exit_code
            raise PlcError(
                "SIM_LOADER_EXITED",
                f"ar000loader exited with code {exit_code} after {elapsed:.1f}s (never listened on {target.ip}:{target.port})",
                data=diag_data,
            )
        raise PlcError(
            "SIM_START_TIMEOUT",
            f"ARsim did not listen on {target.ip}:{target.port} within {timeout}s (elapsed {elapsed:.1f}s)",
            data=diag_data,
        )

    rec = {
        "ip": target.ip,
        "pid": proc.pid,
        "exe": str(loader_exe),
        "project": str(project.root),
        "config": config,
        "dir": str(install_dir),
        "started": datetime.now(timezone.utc).isoformat(),
        "family": project.family,
    }
    rec_json = json.dumps(rec, indent=2)
    record_path_for(target.ip).write_text(rec_json, encoding="utf-8")
    marker_path.write_text(rec_json, encoding="utf-8")

    if foreground:
        try:
            while proc.poll() is None:
                time.sleep(0.5)
        except KeyboardInterrupt:
            sim_stop(target.ip, port=target.port)
            rec["stopped"] = True

    if warnings:
        rec["_warnings"] = warnings
    return rec
