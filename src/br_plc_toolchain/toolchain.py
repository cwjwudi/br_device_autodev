"""B&R Automation Studio and PVI toolchain discovery and config caching."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from br_plc_toolchain.errors import PlcError
from br_plc_toolchain.project import normalize_as_version

try:
    import winreg
except ImportError:  # pragma: no cover
    winreg = None  # type: ignore[assignment]

_CONFIG_VERSION = 1
DEFAULT_NO_DAEMON = False
DEFAULT_DAEMON_IDLE_TIMEOUT = 900


@dataclass(frozen=True)
class DaemonConfig:
    no_daemon: bool = DEFAULT_NO_DAEMON
    idle_timeout: float = float(DEFAULT_DAEMON_IDLE_TIMEOUT)

    def to_dict(self) -> dict[str, Any]:
        idle: int | float = int(self.idle_timeout) if float(self.idle_timeout).is_integer() else float(self.idle_timeout)
        return {
            "no_daemon": bool(self.no_daemon),
            "idle_timeout": idle,
        }


@dataclass(frozen=True)
class ToolchainInfo:
    family: int  # 4 or 6
    build_exe: str | None
    pvi_bin: str | None
    pvi_dll: str | None
    pvitransfer_exe: str | None
    builds: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def toolchain_config_path() -> Path:
    """Return `<install_root>/.data/toolchain.json`."""
    return Path(__file__).resolve().parents[2] / ".data" / "toolchain.json"


def _version_key(path: Path) -> tuple[tuple[int, ...], int, str]:
    nums = tuple(int(x) for x in re.findall(r"\d+", str(path)))
    prefer_en = 1 if "bin-en" in str(path).lower() else 0
    return (nums, prefer_en, str(path).lower())


def _pick_best(candidates: list[Path]) -> Path | None:
    existing = [p for p in candidates if p.exists()]
    if not existing:
        return None
    existing.sort(key=_version_key, reverse=True)
    return existing[0]


def _dedup_existing_dirs(paths: list[Path]) -> list[Path]:
    seen: set[str] = set()
    result: list[Path] = []
    for p in paths:
        norm = os.path.normcase(os.path.normpath(str(p)))
        if norm not in seen and p.is_dir():
            seen.add(norm)
            result.append(p)
    return result


def _read_uninstall_locations(name_prefix: str) -> list[Path]:
    if winreg is None:
        return []
    prefix_lower = name_prefix.lower()
    subkeys = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    )
    found: list[Path] = []
    for hive, subkey in subkeys:
        try:
            with winreg.OpenKey(hive, subkey) as root_key:
                count, _, _ = winreg.QueryInfoKey(root_key)
                for idx in range(count):
                    try:
                        child_name = winreg.EnumKey(root_key, idx)
                        with winreg.OpenKey(root_key, child_name) as item_key:
                            disp, _ = winreg.QueryValueEx(item_key, "DisplayName")
                            if not isinstance(disp, str) or not disp.strip().lower().startswith(prefix_lower):
                                continue
                            loc, _ = winreg.QueryValueEx(item_key, "InstallLocation")
                            if isinstance(loc, str) and loc.strip():
                                found.append(Path(loc.strip().rstrip("\\/")))
                    except OSError:
                        continue
        except OSError:
            continue
    return _dedup_existing_dirs(found)


_AS4_DIR_RE = re.compile(r"^as4(?:\.(\d+)|(\d+))$", re.IGNORECASE)


def _extract_as4_version_from_path(path: Path) -> str | None:
    for part in reversed(path.parts):
        m = _AS4_DIR_RE.match(part)
        if m:
            minor = m.group(1) or m.group(2)
            return f"4.{int(minor)}"
    return None


def _version_sort_key(ver: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", ver))


def _find_build_exes(family: int) -> tuple[Path | None, dict[str, Path]]:
    if family == 6:
        reg_roots = _read_uninstall_locations("Automation Studio 6")
        fallback_roots = _dedup_existing_dirs(
            [Path(r"C:\Program Files (x86)\BRAutomation"), Path(r"C:\Program Files\BRAutomation")]
        )
        for roots in (reg_roots, fallback_roots):
            cands: list[Path] = []
            for root in roots:
                cands.extend(root.glob("AS6/bin-*/BR.AS.Build.exe"))
                cands.extend(root.glob("bin-*/BR.AS.Build.exe"))
            picked = _pick_best(cands)
            if picked is not None:
                return picked, {}
        return None, {}

    if family == 4:
        reg_roots = _dedup_existing_dirs(
            _read_uninstall_locations("Automation Studio 4")
            + _read_uninstall_locations("Automation Studio V4")
        )
        fallback_roots = _dedup_existing_dirs(
            [
                Path(r"C:\Program Files\BRAutomation4"),
                Path(r"C:\Program Files (x86)\BRAutomation4"),
                Path(r"C:\BrAutomation"),
            ]
        )
        resolved: dict[str, Path] = {}
        for roots in (reg_roots, fallback_roots):
            grouped: dict[str, list[Path]] = {}
            for root in roots:
                for pattern in ("AS4*/bin-*/BR.AS.Build.exe", "bin-*/BR.AS.Build.exe"):
                    for cand in root.glob(pattern):
                        ver = _extract_as4_version_from_path(cand)
                        if ver and ver not in resolved and cand.is_file():
                            grouped.setdefault(ver, []).append(cand)
            for ver, cands in grouped.items():
                picked = _pick_best(cands)
                if picked is not None:
                    resolved[ver] = picked
        ordered = {ver: resolved[ver] for ver in sorted(resolved, key=_version_sort_key)}
        best = ordered[next(reversed(ordered))] if ordered else None
        return best, ordered

    return None, {}


def _read_app_path_reg(exe_name: str) -> Path | None:
    if winreg is None:
        return None
    subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}"
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(hive, subkey) as key:
                val, _ = winreg.QueryValueEx(key, "Path")
                if isinstance(val, str) and val.strip():
                    p = Path(val.strip().rstrip(";"))
                    if p.is_dir():
                        return p
        except OSError:
            continue
    return None


def _find_pvi_bin(family: int) -> Path | None:
    exe_name = "Pvi6Man.exe" if family == 6 else "PviMan.exe"
    reg_dir = _read_app_path_reg(exe_name)
    if reg_dir is not None:
        return reg_dir

    if family == 6:
        reg_roots = _read_uninstall_locations("Automation Net PVI 6")
        fallback_roots = _dedup_existing_dirs(
            [Path(r"C:\Program Files (x86)\BRAutomation"), Path(r"C:\Program Files\BRAutomation")]
        )
        for roots in (reg_roots, fallback_roots):
            cands: list[Path] = []
            for root in roots:
                cands.append(root / "PVI6" / "Bin")
                cands.append(root / "Bin")
            picked = _pick_best(cands)
            if picked is not None:
                return picked
    elif family == 4:
        reg_roots = _read_uninstall_locations("Automation Net PVI 4")
        fallback_roots = _dedup_existing_dirs(
            [
                Path(r"C:\Program Files\BRAutomation4\PVI"),
                Path(r"C:\Program Files (x86)\BRAutomation4\PVI"),
                Path(r"C:\BrAutomation\PVI"),
            ]
        )
        for roots in (reg_roots, fallback_roots):
            cands = []
            for root in roots:
                cands.extend(root.glob("PVI/V4.*/Bin"))
                cands.extend(root.glob("V4.*/Bin"))
            picked = _pick_best(cands)
            if picked is not None:
                return picked
    return None


def _scan_toolchain(family: int) -> ToolchainInfo:
    build_exe, build_exes = _find_build_exes(family)
    pvi_bin = _find_pvi_bin(family)
    dll_name = "Pvi6Com64.dll" if family == 6 else "PviCom64.dll"
    pvi_dll = (pvi_bin / dll_name) if pvi_bin and (pvi_bin / dll_name).is_file() else None
    pvit = (pvi_bin.parent / "PVI" / "Tools" / "PVITransfer" / "PVITransfer.exe") if pvi_bin else None
    pvitransfer_exe = pvit if (pvit and pvit.is_file()) else None
    return ToolchainInfo(
        family=family,
        build_exe=str(build_exe) if build_exe else None,
        pvi_bin=str(pvi_bin) if pvi_bin else None,
        pvi_dll=str(pvi_dll) if pvi_dll else None,
        pvitransfer_exe=str(pvitransfer_exe) if pvitransfer_exe else None,
        builds={ver: str(path) for ver, path in build_exes.items()},
    )


def _validate_cached_entry(raw: Any, family: int) -> ToolchainInfo | None:
    if not isinstance(raw, dict):
        return None
    if raw.get("family") != family:
        return None

    checks: tuple[tuple[str, bool], ...] = (
        ("build_exe", True),
        ("pvi_bin", False),
        ("pvi_dll", True),
        ("pvitransfer_exe", True),
    )
    parsed: dict[str, str | None] = {}
    for key, is_file in checks:
        val = raw.get(key)
        if val is None:
            parsed[key] = None
            continue
        if not isinstance(val, str) or not val.strip():
            return None
        p = Path(val)
        ok = p.is_file() if is_file else p.is_dir()
        if not ok:
            return None
        parsed[key] = val

    raw_builds = raw.get("builds")
    builds: dict[str, str] = {}
    if raw_builds is not None:
        if not isinstance(raw_builds, dict):
            return None
        for ver, path_val in raw_builds.items():
            if not isinstance(ver, str) or not ver.strip() or not isinstance(path_val, str) or not path_val.strip():
                return None
            if not Path(path_val).is_file():
                return None
            builds[ver.strip()] = path_val
    elif family == 4 and parsed["build_exe"]:
        inferred = _extract_as4_version_from_path(Path(parsed["build_exe"]))
        if inferred:
            builds[inferred] = parsed["build_exe"]

    return ToolchainInfo(
        family=family,
        build_exe=parsed["build_exe"],
        pvi_bin=parsed["pvi_bin"],
        pvi_dll=parsed["pvi_dll"],
        pvitransfer_exe=parsed["pvitransfer_exe"],
        builds=builds,
    )


def _load_config(cfg_path: Path) -> tuple[dict[str, Any] | None, str | None]:
    if not cfg_path.is_file():
        return None, None
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, str(exc)
    if not isinstance(data, dict):
        return None, f"expected JSON object, got {type(data).__name__}"
    return data, None


def _backup_invalid_config(cfg_path: Path) -> Path | None:
    """Back up an unparseable toolchain.json to toolchain.json.bak before overwriting."""
    bak_path = cfg_path.with_name(f"{cfg_path.name}.bak")
    try:
        shutil.copy2(cfg_path, bak_path)
        return bak_path
    except OSError:
        return None


def _warn_invalid_config(cfg_path: Path, reason: str, *, backup_path: Path | None = None) -> None:
    msg = f"warning: failed to parse {cfg_path} ({reason})"
    if backup_path is not None:
        msg += f"; backed up original to {backup_path} and regenerating with defaults"
    else:
        msg += "; falling back to defaults"
    print(msg, file=sys.stderr)


def _save_config(cfg_path: Path, data: dict[str, Any]) -> None:
    try:
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
        fd, tmp_name = tempfile.mkstemp(dir=str(cfg_path.parent), prefix=".toolchain-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.replace(tmp_name, cfg_path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    except OSError:
        # Non-fatal if install directory is read-only
        pass


def _parse_daemon_config(raw: Any) -> tuple[DaemonConfig, bool]:
    """Parse `daemon` section from toolchain.json; return (config, needs_save)."""
    if not isinstance(raw, dict):
        return DaemonConfig(), True

    needs_save = False
    raw_no_daemon = raw.get("no_daemon")
    if isinstance(raw_no_daemon, bool):
        no_daemon = raw_no_daemon
    elif raw_no_daemon in (0, 1):
        no_daemon = bool(raw_no_daemon)
    else:
        no_daemon = DEFAULT_NO_DAEMON
        needs_save = True

    raw_idle = raw.get("idle_timeout")
    if isinstance(raw_idle, (int, float)) and not isinstance(raw_idle, bool) and raw_idle > 0:
        idle_timeout = float(raw_idle)
    else:
        idle_timeout = float(DEFAULT_DAEMON_IDLE_TIMEOUT)
        needs_save = True

    return DaemonConfig(no_daemon=no_daemon, idle_timeout=idle_timeout), needs_save


def load_daemon_config() -> DaemonConfig:
    """Load daemon settings from `<install_root>/.data/toolchain.json`."""
    cfg_path = toolchain_config_path()
    cfg, load_err = _load_config(cfg_path)
    if cfg is None:
        if load_err is not None:
            _warn_invalid_config(cfg_path, load_err)
        return DaemonConfig()
    daemon_cfg, needs_save = _parse_daemon_config(cfg.get("daemon"))
    if needs_save:
        updated = dict(cfg)
        updated["daemon"] = daemon_cfg.to_dict()
        _save_config(cfg_path, updated)
    return daemon_cfg


def discover_toolchain(family: int, *, refresh: bool = False) -> ToolchainInfo:
    if family not in (4, 6):
        raise PlcError("USAGE", f"Unsupported toolchain family: {family}")

    cfg_path = toolchain_config_path()
    key = f"as{family}"
    existing_cfg, load_err = _load_config(cfg_path)
    daemon_cfg, daemon_needs_save = _parse_daemon_config(
        existing_cfg.get("daemon") if existing_cfg is not None else None
    )
    cfg = None if refresh else existing_cfg

    if cfg is not None:
        cached = _validate_cached_entry(cfg.get(key), family)
        if cached is not None:
            if daemon_needs_save:
                updated = dict(cfg)
                updated["daemon"] = daemon_cfg.to_dict()
                _save_config(cfg_path, updated)
            return cached

    # Cache missing, invalid, or refresh requested: scan and persist both families
    as4 = _scan_toolchain(4)
    as6 = _scan_toolchain(6)
    if cfg is not None and not refresh:
        # Preserve other family if it was still valid
        other_fam = 6 if family == 4 else 4
        other_key = f"as{other_fam}"
        other_cached = _validate_cached_entry(cfg.get(other_key), other_fam)
        if other_cached is not None:
            if other_fam == 4:
                as4 = other_cached
            else:
                as6 = other_cached

    if load_err is not None:
        bak_path = _backup_invalid_config(cfg_path)
        _warn_invalid_config(cfg_path, load_err, backup_path=bak_path)

    _save_config(
        cfg_path,
        {
            "version": _CONFIG_VERSION,
            "daemon": daemon_cfg.to_dict(),
            "as4": as4.to_dict(),
            "as6": as6.to_dict(),
        },
    )
    return as4 if family == 4 else as6


def discover_all(*, refresh: bool = False) -> dict[str, dict[str, Any]]:
    if refresh:
        as4 = discover_toolchain(4, refresh=True)
        as6 = discover_toolchain(6, refresh=False)
    else:
        as4 = discover_toolchain(4)
        as6 = discover_toolchain(6)
    return {
        "as4": as4.to_dict(),
        "as6": as6.to_dict(),
    }


def resolve_build_exe(
    family: int,
    version: str | None = None,
    *,
    project_version: str | None = None,
) -> Path:
    """Resolve BR.AS.Build.exe for the given AS family and exact minor version (for AS4)."""
    if family not in (4, 6):
        raise PlcError("USAGE", f"Unsupported toolchain family: {family}")

    wanted = normalize_as_version(version) if version else None
    if wanted is not None and wanted.split(".", 1)[0] != str(family):
        raise PlcError("USAGE", f"Requested AS version '{wanted}' does not match project family AS{family}")
    if family == 4 and wanted is not None and "." not in wanted:
        raise PlcError(
            "USAGE",
            f"AS4 requires a minor version (got {version!r}); specify e.g. --as-version 4.10 or 4.12",
        )

    tc = discover_toolchain(family)
    if family == 4 and wanted is not None:
        exe = tc.builds.get(wanted)
        if not exe:
            tc = discover_toolchain(4, refresh=True)
            exe = tc.builds.get(wanted)
        if exe and Path(exe).is_file():
            return Path(exe)
        installed = sorted(tc.builds, key=_version_sort_key)
        proj_ver: str | None = None
        if project_version:
            try:
                proj_ver = normalize_as_version(project_version)
            except PlcError:
                proj_ver = None
        if not installed:
            hint = f"Install Automation Studio {wanted} and retry."
        elif proj_ver and proj_ver in installed:
            hint = (
                f"Installed AS4 versions: {', '.join(installed)}. "
                f"Project .apj targets AS {proj_ver}; pass --as-version {proj_ver} (or remove the override) to match the project, or install AS {wanted}."
            )
        else:
            hint = (
                f"Installed AS4 versions: {', '.join(installed)}. "
                f"Install AS {wanted}, or pass --as-version <version> to override "
                f"(note: building with a different AS4 minor version may upgrade or fail to open the project)."
            )
        raise PlcError("TOOLCHAIN_NOT_FOUND", f"BR.AS.Build.exe for AS {wanted} was not found", hint=hint)

    if not tc.build_exe:
        tc = discover_toolchain(family, refresh=True)
    if not tc.build_exe:
        raise PlcError("TOOLCHAIN_NOT_FOUND", f"BR.AS.Build.exe not found for AS{family}")
    return Path(tc.build_exe)


def resolve_pvi_family(explicit: str | int | None = None, project_family: int | None = None) -> int:
    if explicit is not None:
        return int(explicit)
    if project_family in (4, 6):
        return int(project_family)
    tc6 = discover_toolchain(6)
    if tc6.pvi_dll or tc6.pvitransfer_exe:
        return 6
    tc4 = discover_toolchain(4)
    if tc4.pvi_dll or tc4.pvitransfer_exe:
        return 4
    raise PlcError("TOOLCHAIN_NOT_FOUND", "Neither PVI6 nor PVI4 installation was found")
