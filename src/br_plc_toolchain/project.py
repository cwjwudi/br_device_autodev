"""AS project discovery, configuration resolution, and br-auto-dev.json parsing."""

from __future__ import annotations

import ipaddress
import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from br_plc_toolchain.errors import PlcError

VALID_ROLES = {"arsim", "test", "production"}
_APJ_PI_RE = re.compile(r"<\?AutomationStudio\s+([^?]+)\?>", re.IGNORECASE)
_ATTR_RE = re.compile(r'(\w+)\s*=\s*"([^"]*)"')


@dataclass(frozen=True)
class TargetInfo:
    name: str
    ip: str
    role: str
    port: int = 11169
    allow_write: bool = False
    allow_download: bool = False
    write_blacklist: tuple[str, ...] = ()
    write_whitelist: tuple[str, ...] = ()


@dataclass(frozen=True)
class ProjectInfo:
    root: Path
    apj: Path
    family: str  # "AS4" or "AS6"
    configs: tuple[str, ...]
    active_config: str | None
    raw_config: dict[str, Any] = field(default_factory=dict)
    as_version: str | None = None  # e.g. "4.10", "4.12", "6.5"

    @property
    def pvi_family(self) -> int:
        return 4 if self.family == "AS4" else 6


def _localname(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def is_loopback_ip(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip) in ipaddress.ip_network("127.0.0.0/8")
    except ValueError:
        return False


def find_apj(project_arg: str | Path | None = None, cwd: Path | None = None) -> Path:
    if project_arg is not None:
        p = Path(project_arg).expanduser().resolve()
        if p.is_file() and p.suffix.lower() == ".apj":
            return p
        if p.is_dir():
            apjs = sorted(p.glob("*.apj"))
            if len(apjs) == 1:
                return apjs[0]
            if len(apjs) > 1:
                raise PlcError("USAGE", f"Multiple .apj files in {p}; specify one with -p")
        raise PlcError("PROJECT_NOT_FOUND", f"No .apj project found at {p}")

    cur = (cwd or Path.cwd()).resolve()
    for d in (cur, *cur.parents):
        apjs = sorted(d.glob("*.apj"))
        if len(apjs) == 1:
            return apjs[0]
        if len(apjs) > 1:
            raise PlcError("USAGE", f"Multiple .apj files in {d}; specify one with -p")
    raise PlcError("PROJECT_NOT_FOUND", f"No .apj project found in {cur} or its parents")


_AS_VER_RE = re.compile(r"^(?:as)?(\d+)(?:\.(\d+))?", re.IGNORECASE)


def normalize_as_version(raw: str) -> str:
    """Normalize AS version like '4.10.2.37', 'AS410', '412', '6.5' -> '4.10', '4.12', '6.5'."""
    s = raw.strip()
    m = _AS_VER_RE.match(s)
    if not m:
        raise PlcError("USAGE", f"Invalid Automation Studio version: {raw!r}")
    head, minor = m.group(1), m.group(2)
    if minor is not None:
        return f"{int(head)}.{int(minor)}"
    if len(head) >= 2 and head[0] == "4":
        return f"4.{int(head[1:])}"
    return str(int(head))


def detect_as_version(apj: Path) -> tuple[str, str]:
    """Return (family, as_version) parsed from .apj header."""
    head = apj.read_text(encoding="utf-8-sig", errors="replace")[:512]
    m = _APJ_PI_RE.search(head)
    if not m:
        raise PlcError("USAGE", f"Cannot detect Automation Studio version from {apj}")
    attrs = dict(_ATTR_RE.findall(m.group(1)))
    ver = (attrs.get("WorkingVersion") or attrs.get("Version") or "").strip()
    major = ver.split(".", 1)[0].strip()
    if major not in ("4", "6"):
        raise PlcError("USAGE", f"Unsupported Automation Studio version '{ver}' in {apj}")
    return f"AS{major}", normalize_as_version(ver)


def detect_as_family(apj: Path) -> str:
    return detect_as_version(apj)[0]


def list_configs(project_root: Path) -> list[str]:
    pkg = project_root / "Physical" / "Physical.pkg"
    if not pkg.is_file():
        return []
    root = ET.parse(pkg).getroot()
    configs: list[str] = []
    for elem in root.iter():
        if _localname(elem.tag) == "Object" and elem.attrib.get("Type") == "Configuration":
            name = (elem.text or "").strip()
            if name:
                configs.append(name)
    return configs


def read_last_user_config(project_root: Path) -> str | None:
    last_user = project_root / "LastUser.set"
    if not last_user.is_file():
        return None
    try:
        root = ET.parse(last_user).getroot()
    except ET.ParseError:
        return None
    for elem in root.iter():
        if _localname(elem.tag) == "ConfigurationManager":
            name = elem.attrib.get("ActiveConfigurationName", "").strip()
            if name:
                return name
    return None


def find_cpu_dir(project_root: Path, config: str) -> str:
    cfg_dir = project_root / "Physical" / config
    if not cfg_dir.is_dir():
        raise PlcError("CONFIG_REQUIRED", f"Configuration directory not found: {cfg_dir}")
    for child in sorted(cfg_dir.iterdir()):
        if child.is_dir() and (child / "Cpu.pkg").is_file():
            return child.name
    raise PlcError("CONFIG_REQUIRED", f"No Cpu.pkg directory found under {cfg_dir}")


def hardware_hw_path(project_root: Path, config: str) -> Path:
    return project_root / "Physical" / config / "Hardware.hw"


def _child_param(elem: ET.Element, param_id: str) -> str | None:
    for child in elem:
        if _localname(child.tag) == "Parameter" and child.attrib.get("ID") == param_id:
            return child.attrib.get("Value", "").strip()
    return None


def _pc_any_arsim_ip(root: ET.Element) -> str | None:
    # PC_any on AR Simulation (AR000) has no SimulationIPAddress; ARsim binds the IF3 Ethernet address.
    for module in root.iter():
        if _localname(module.tag) != "Module" or module.attrib.get("Type") != "PC_any":
            continue
        if (_child_param(module, "AutomationRuntime") or "AR000") != "AR000":
            continue
        for conn in module:
            if _localname(conn.tag) == "Connector" and conn.attrib.get("Name") == "IF3":
                return _child_param(conn, "InternetAddress") or "127.0.0.1"
        return "127.0.0.1"
    return None


def read_simulation_ip(project_root: Path, config: str) -> str:
    hw = hardware_hw_path(project_root, config)
    if not hw.is_file():
        return "127.0.0.1"
    try:
        root = ET.parse(hw).getroot()
    except ET.ParseError:
        return "127.0.0.1"
    pc_any_ip = _pc_any_arsim_ip(root)
    if pc_any_ip is not None:
        return pc_any_ip
    for elem in root.iter():
        if _localname(elem.tag) == "Parameter" and elem.attrib.get("ID") == "SimulationIPAddress":
            val = elem.attrib.get("Value", "").strip()
            if val:
                return val
    return "127.0.0.1"


def ruc_package_path(project_root: Path, config: str, cpu_dir: str) -> Path:
    return project_root / "Binaries" / config / cpu_dir / "RUCPackage" / "RUCPackage.zip"


def load_br_auto_dev(project_root: Path) -> dict[str, Any]:
    cfg_path = project_root / "br-auto-dev.json"
    if not cfg_path.is_file():
        return {}
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PlcError("USAGE", f"Invalid br-auto-dev.json at {cfg_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise PlcError("USAGE", f"br-auto-dev.json must be a JSON object: {cfg_path}")
    return data


def load_project(project_arg: str | Path | None = None, cwd: Path | None = None) -> ProjectInfo:
    apj = find_apj(project_arg, cwd=cwd)
    root = apj.parent
    family, as_version = detect_as_version(apj)
    return ProjectInfo(
        root=root,
        apj=apj,
        family=family,
        configs=tuple(list_configs(root)),
        active_config=read_last_user_config(root),
        raw_config=load_br_auto_dev(root),
        as_version=as_version,
    )


def resolve_config(project: ProjectInfo, cli_config: str | None = None) -> str:
    if cli_config:
        return cli_config
    cfg = project.raw_config.get("config")
    if isinstance(cfg, str) and cfg.strip():
        return cfg.strip()
    if project.active_config:
        return project.active_config
    if len(project.configs) == 1:
        return project.configs[0]
    hint = f"Available configs: {', '.join(project.configs)}" if project.configs else None
    raise PlcError("CONFIG_REQUIRED", "Configuration name is required", hint=hint)


def _normalize_role(raw_role: Any) -> str:
    if not isinstance(raw_role, str):
        return "unknown"
    r = raw_role.strip().lower()
    if r == "dedicated_test_plc":
        return "test"
    return r if r in VALID_ROLES else "unknown"


def _str_list(val: Any) -> list[str]:
    if isinstance(val, list):
        return [str(x) for x in val if isinstance(x, str) and x]
    return []


def resolve_target(
    project: ProjectInfo | None = None,
    *,
    config: str | None = None,
    cli_target: str | None = None,
    cli_ip: str | None = None,
) -> TargetInfo:
    raw = project.raw_config if project else {}
    top_pvi = raw.get("pvi") if isinstance(raw.get("pvi"), dict) else {}
    top_bl = _str_list(raw.get("write_blacklist")) + _str_list(top_pvi.get("write_blacklist"))
    top_wl = _str_list(raw.get("write_whitelist")) + _str_list(top_pvi.get("write_whitelist"))

    if cli_ip:
        role = "arsim" if is_loopback_ip(cli_ip) else "unknown"
        return TargetInfo(
            name=f"ip:{cli_ip}",
            ip=cli_ip,
            role=role,
            write_blacklist=tuple(top_bl),
            write_whitelist=tuple(top_wl),
        )

    targets = raw.get("targets") if isinstance(raw.get("targets"), dict) else {}
    chosen_name = cli_target or (raw.get("target") if isinstance(raw.get("target"), str) else None)
    if chosen_name:
        entry = targets.get(chosen_name)
        if not isinstance(entry, dict):
            avail = ", ".join(sorted(targets)) or "(none)"
            raise PlcError("TARGET_UNKNOWN", f"Unknown target '{chosen_name}'", hint=f"Configured targets: {avail}")
        role = _normalize_role(entry.get("role"))
        ip = str(entry.get("ip") or "").strip()
        if not ip:
            raise PlcError("USAGE", f"Target '{chosen_name}' is missing 'ip'")
        port = int(entry.get("port", 11169))

        t_pvi = entry.get("pvi") if isinstance(entry.get("pvi"), dict) else {}
        eff_policy = t_pvi.get("write_policy", top_pvi.get("write_policy"))
        allow_write = bool(entry.get("allow_write", False))
        if role == "test" and eff_policy in ("whitelist", "blacklist"):
            allow_write = True
        allow_download = bool(entry.get("allow_download", False) or entry.get("allow_auto_download", False))

        bl = list(top_bl) + _str_list(entry.get("write_blacklist")) + _str_list(t_pvi.get("write_blacklist"))
        wl = list(top_wl) + _str_list(entry.get("write_whitelist")) + _str_list(t_pvi.get("write_whitelist"))
        return TargetInfo(
            name=chosen_name,
            ip=ip,
            role=role,
            port=port,
            allow_write=allow_write,
            allow_download=allow_download,
            write_blacklist=tuple(dict.fromkeys(bl)),
            write_whitelist=tuple(dict.fromkeys(wl)),
        )

    # Built-in default arsim target
    sim_ip = "127.0.0.1"
    if project and project.family == "AS4":
        cfg = config or (project.raw_config.get("config") if isinstance(project.raw_config.get("config"), str) else None) or project.active_config
        if cfg:
            sim_ip = read_simulation_ip(project.root, cfg)
    return TargetInfo(
        name="arsim",
        ip=sim_ip,
        role="arsim",
        write_blacklist=tuple(top_bl),
        write_whitelist=tuple(top_wl),
    )
