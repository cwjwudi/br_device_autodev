"""B&R Automation Studio and PVI toolchain discovery and config caching."""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from br_plc_toolchain.errors import PlcError

try:
    import winreg
except ImportError:  # pragma: no cover
    winreg = None  # type: ignore[assignment]

_CONFIG_VERSION = 1


@dataclass(frozen=True)
class ToolchainInfo:
    family: int  # 4 or 6
    build_exe: str | None
    pvi_bin: str | None
    pvi_dll: str | None
    pvitransfer_exe: str | None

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


def _find_build_exe(family: int) -> Path | None:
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
                return picked
    elif family == 4:
        reg_roots = _read_uninstall_locations("Automation Studio 4")
        fallback_roots = _dedup_existing_dirs(
            [
                Path(r"C:\Program Files\BRAutomation4"),
                Path(r"C:\Program Files (x86)\BRAutomation4"),
                Path(r"C:\BrAutomation"),
            ]
        )
        for roots in (reg_roots, fallback_roots):
            cands = []
            for root in roots:
                cands.extend(root.glob("AS4*/bin-*/BR.AS.Build.exe"))
            picked = _pick_best(cands)
            if picked is not None:
                return picked
    return None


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
    build_exe = _find_build_exe(family)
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

    return ToolchainInfo(
        family=family,
        build_exe=parsed["build_exe"],
        pvi_bin=parsed["pvi_bin"],
        pvi_dll=parsed["pvi_dll"],
        pvitransfer_exe=parsed["pvitransfer_exe"],
    )


def _load_config(cfg_path: Path) -> dict[str, Any] | None:
    if not cfg_path.is_file():
        return None
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    return data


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


def discover_toolchain(family: int, *, refresh: bool = False) -> ToolchainInfo:
    if family not in (4, 6):
        raise PlcError("USAGE", f"Unsupported toolchain family: {family}")

    cfg_path = toolchain_config_path()
    key = f"as{family}"
    cfg = None if refresh else _load_config(cfg_path)

    if cfg is not None:
        cached = _validate_cached_entry(cfg.get(key), family)
        if cached is not None:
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

    _save_config(
        cfg_path,
        {
            "version": _CONFIG_VERSION,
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
