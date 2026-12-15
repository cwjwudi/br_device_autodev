"""RUC package inspection, download safety validation, and PVITransfer download execution."""

from __future__ import annotations

import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from br_plc_toolchain import daemon, pvitransfer
from br_plc_toolchain.errors import PlcError
from br_plc_toolchain.policy import check_download, check_download_role, is_simulation_package
from br_plc_toolchain.project import TargetInfo


def parse_project_information(xml_bytes: bytes) -> dict[str, Any]:
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise PlcError("RUC_NOT_FOUND", f"Invalid ProjectInformation.xml: {exc}") from exc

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


def read_ruc_info(zip_path: Path) -> dict[str, Any]:
    if not zip_path.is_file():
        raise PlcError("RUC_NOT_FOUND", f"RUC package not found: {zip_path}", hint="Run `plc-cli build --ruc` first")
    try:
        with zipfile.ZipFile(zip_path) as zf:
            xml_name = next((n for n in zf.namelist() if n.lower().endswith("projectinformation.xml")), None)
            if not xml_name:
                raise PlcError("RUC_NOT_FOUND", f"ProjectInformation.xml missing inside {zip_path}")
            return parse_project_information(zf.read(xml_name))
    except (OSError, zipfile.BadZipFile) as exc:
        raise PlcError("RUC_NOT_FOUND", f"Failed to open RUC zip {zip_path}: {exc}") from exc


def run_transfer(
    target: TargetInfo,
    pvi_family: int,
    ruc_path: Path,
    *,
    execute: bool = False,
    timeout: float = 300.0,
) -> dict[str, Any]:
    # Check role BEFORE any network probe
    check_download_role(target)
    pkg_info = read_ruc_info(ruc_path)
    probe_before = pvitransfer.probe(target.ip, port=target.port, pvi_family=pvi_family)
    warnings = check_download(target, pkg_info, probe_before)

    if not execute:
        res: dict[str, Any] = {
            "executed": False,
            "target": target.ip,
            "role": target.role,
            "package": str(ruc_path),
            "package_info": pkg_info,
            "probe": probe_before,
        }
        if warnings:
            res["_warnings"] = warnings
        return res

    transfer_pil = ruc_path.parent / "Transfer.pil"
    if transfer_pil.is_file():
        conn_arg = f"-Conn:\"'/IF=tcpip', '/IP={target.ip} /COMT=2500 /AM=* /PT={target.port}', 'WT=60', 'IGNORE'\""
        pvit_res = pvitransfer.run(
            transfer_pil,
            pvi_family=pvi_family,
            cwd=ruc_path.parent,
            extra_args=conn_arg,
            timeout=timeout,
        )
    else:
        pil_lines = [
            pvitransfer.connection_line(target.ip, port=target.port, wt=60),
            f'Transfer "{ruc_path.name}", "KeepPvValues=0 ExecuteInitExit=1 InstallMode=Consistent InstallRestriction=AllowUpdatesWithoutDataLoss IgnoreVersion=1"',
        ]
        pvit_res = pvitransfer.run(
            pil_lines,
            pvi_family=pvi_family,
            cwd=ruc_path.parent,
            timeout=timeout,
        )

    if pvit_res["completion"] == "timeout":
        raise PlcError("PVITRANSFER_TIMEOUT", f"Transfer timed out for {target.ip}", data={"log": pvit_res["log_path"]})
    if pvit_res["completion"] != "success":
        raise PlcError(
            "PVITRANSFER_FAILED",
            f"Transfer failed for {target.ip}",
            data={"log": pvit_res["log_path"], "lines": pvit_res["lines"][-15:]},
        )

    # Notify daemon to invalidate cached PVI links for this target
    daemon.notify_invalidate(pvi_family, target.ip, target.port)

    # Post-download probe (allow brief reboot settle)
    probe_after: dict[str, Any] | None = None
    last_err: Exception | None = None
    for _ in range(3):
        try:
            probe_after = pvitransfer.probe(target.ip, port=target.port, pvi_family=pvi_family, wt=15)
            break
        except PlcError as exc:
            last_err = exc
            time.sleep(2.0)
    if probe_after is None:
        raise last_err or PlcError("PVITRANSFER_FAILED", "Post-transfer probe failed")

    out: dict[str, Any] = {
        "executed": True,
        "target": target.ip,
        "role": target.role,
        "package": str(ruc_path),
        "package_info": pkg_info,
        "probe_before": probe_before,
        "probe_after": probe_after,
        "log": pvit_res["log_path"],
    }
    if warnings:
        out["_warnings"] = warnings
    return out
