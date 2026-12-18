"""Minimal safety policy rules (pure functions, no network access)."""

from __future__ import annotations

import fnmatch
from pathlib import Path
from typing import Any

from br_plc_toolchain.errors import PlcError
from br_plc_toolchain.project import ProjectInfo, TargetInfo, hardware_hw_path, is_loopback_ip, read_simulation_ip

BUILTIN_FORBIDDEN = ("*safety*", "*safeio*", "*physicalio*", "*iomap*", "iomodule:*")
# PC_any.hwx maps OrderNumber="PC" to AR000 HardwareID="1A4000.00".
_ARSIM_CPU_ALIASES: dict[str, set[str]] = {
    "pc": {"1a4000.00"},
    "1a4000.00": {"pc"},
}


def _cpu_matches(probe_cpu: str, pkg_cpus: list[str], *, allow_arsim_aliases: bool = False) -> bool:
    target = probe_cpu.lower()
    for cpu in pkg_cpus:
        cand = cpu.lower()
        if target == cand:
            return True
        if allow_arsim_aliases and target in _ARSIM_CPU_ALIASES.get(cand, ()):
            return True
    return False


def _deny(msg: str, hint: str | None = None) -> None:
    raise PlcError("POLICY_DENIED", msg, hint=hint)


def _matches_rule(full_name: str, pattern: str) -> bool:
    nl, pl = full_name.lower(), pattern.lower()
    return fnmatch.fnmatchcase(nl, pl) or (nl.startswith(pl) and len(nl) > len(pl) and nl[len(pl)] in ".[")


def check_write(target: TargetInfo, full_name: str) -> None:
    if not (target.role == "arsim" or (target.role == "test" and target.allow_write)):
        _deny(f"Write denied for target '{target.name}' with role '{target.role}'")
    lowered = full_name.lower()
    for pat in BUILTIN_FORBIDDEN:
        if fnmatch.fnmatchcase(lowered, pat):
            _deny(f"Variable '{full_name}' matches built-in forbidden pattern '{pat}'")
    for pat in target.write_blacklist:
        if _matches_rule(full_name, pat):
            _deny(f"Variable '{full_name}' is blocked by write_blacklist '{pat}'")
    if target.write_whitelist and not any(_matches_rule(full_name, pat) for pat in target.write_whitelist):
        _deny(f"Variable '{full_name}' is not in write_whitelist")


def check_restart(target: TargetInfo) -> None:
    if not (target.role == "arsim" or (target.role == "test" and target.allow_write)):
        _deny(f"Restart denied for target '{target.name}' with role '{target.role}'")


def is_simulation_package(package_info: dict[str, Any]) -> bool:
    if "is_simulation" in package_info:
        return bool(package_info["is_simulation"])
    return str(package_info.get("cpu_type") or "").strip().upper() == "AR000" or "sim" in str(package_info.get("runtime_type") or "").lower()


def check_download_role(target: TargetInfo) -> None:
    if not (target.role == "arsim" or (target.role == "test" and target.allow_download)):
        _deny(f"Download denied for target '{target.name}' with role '{target.role}'")


def check_download(target: TargetInfo, package_info: dict[str, Any], probe: dict[str, Any]) -> list[str]:
    check_download_role(target)
    sim_pkg = is_simulation_package(package_info)
    if sim_pkg != (target.role == "arsim"):
        _deny(f"Package/target mismatch: simulation_package={sim_pkg}, target_role='{target.role}'")

    warnings: list[str] = []
    probe_cpu = str(probe.get("cpu_type") or "").strip()
    pkg_cpus = [str(package_info.get(k) or "").strip() for k in ("order_number", "compatible_cpu_code") if str(package_info.get(k) or "").strip()]
    if probe_cpu and pkg_cpus and not _cpu_matches(probe_cpu, pkg_cpus, allow_arsim_aliases=(sim_pkg and target.role == "arsim")):
        msg = f"CPU mismatch: target={probe_cpu}, package={pkg_cpus}"
        warnings.append(msg) if target.role == "arsim" else _deny(msg)

    probe_ar = str(probe.get("ar_version") or probe.get("ssw_version") or "").strip()
    pkg_ar = str(package_info.get("ar_version") or "").strip()
    if probe_ar and pkg_ar and probe_ar.lower() != pkg_ar.lower():
        msg = f"AR version mismatch: target={probe_ar}, package={pkg_ar}"
        warnings.append(msg) if target.role == "arsim" else _deny(msg)
    return warnings


def check_sim(
    target: TargetInfo,
    project: ProjectInfo | None = None,
    config: str | None = None,
    *,
    ruc_path: Path | None = None,
    check_ruc_freshness: bool = True,
) -> None:
    if target.role != "arsim":
        _deny(f"sim command requires arsim role, got '{target.role}'")
    if not is_loopback_ip(target.ip):
        _deny(f"sim target IP must be in 127.0.0.0/8, got '{target.ip}'")
    if project and project.family == "AS4" and config:
        hw_ip = read_simulation_ip(project.root, config)
        if hw_ip != target.ip:
            _deny(
                f"AS4 simulation IP in Hardware.hw ({hw_ip}) != target IP ({target.ip})",
                hint="Update Hardware.hw (SimulationIPAddress; for PC_any: IF3 InternetAddress) or the target IP, then rebuild",
            )
        if check_ruc_freshness and ruc_path and ruc_path.is_file():
            hw = hardware_hw_path(project.root, config)
            if hw.is_file() and ruc_path.stat().st_mtime < hw.stat().st_mtime:
                _deny("RUC package is older than Hardware.hw", hint="Rebuild with `plc-cli build --sim --ruc`")


def check_logger_module(name: str) -> None:
    if "safe" in name.lower():
        _deny(f"Logger module '{name}' is forbidden (contains 'safe')")
