"""B&R Automation Studio and PVI toolchain discovery."""

from __future__ import annotations

import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from br_plc_toolchain.errors import PlcError

try:
    import winreg
except ImportError:  # pragma: no cover
    winreg = None  # type: ignore[assignment]


@dataclass(frozen=True)
class ToolchainInfo:
    family: int  # 4 or 6
    build_exe: str | None
    pvi_bin: str | None
    pvi_dll: str | None
    pvitransfer_exe: str | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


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


def _find_build_exe(family: int) -> Path | None:
    env_key = f"BR_PLC_AS{family}_BIN"
    override = os.environ.get(env_key, "").strip()
    if override:
        p = Path(override)
        cand = p if p.name.lower() == "br.as.build.exe" else p / "BR.AS.Build.exe"
        return cand if cand.is_file() else None

    cands: list[Path] = []
    if family == 6:
        base = Path(r"C:\Program Files (x86)\BRAutomation\AS6")
        if base.is_dir():
            cands.extend(base.glob("bin-*/BR.AS.Build.exe"))
    elif family == 4:
        for root in (Path(r"C:\Program Files\BRAutomation4"), Path(r"C:\Program Files (x86)\BRAutomation4"), Path(r"C:\BrAutomation")):
            if root.is_dir():
                cands.extend(root.glob("AS4*/bin-*/BR.AS.Build.exe"))
    return _pick_best(cands)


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
    env_key = f"BR_PLC_PVI{family}_BIN"
    override = os.environ.get(env_key, "").strip()
    if override:
        p = Path(override)
        return p if p.is_dir() else None

    exe_name = "Pvi6Man.exe" if family == 6 else "PviMan.exe"
    reg_dir = _read_app_path_reg(exe_name)
    if reg_dir is not None:
        return reg_dir

    cands: list[Path] = []
    if family == 6:
        cands.append(Path(r"C:\Program Files (x86)\BRAutomation\PVI6\Bin"))
    elif family == 4:
        for root in (Path(r"C:\Program Files\BRAutomation4\PVI"), Path(r"C:\Program Files (x86)\BRAutomation4\PVI"), Path(r"C:\BrAutomation\PVI")):
            if root.is_dir():
                cands.extend(root.glob("V4.*/Bin"))
    return _pick_best(cands)


def discover_toolchain(family: int) -> ToolchainInfo:
    if family not in (4, 6):
        raise PlcError("USAGE", f"Unsupported toolchain family: {family}")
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


def discover_all() -> dict[str, dict[str, Any]]:
    return {
        "as4": discover_toolchain(4).to_dict(),
        "as6": discover_toolchain(6).to_dict(),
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
