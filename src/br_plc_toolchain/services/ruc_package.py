"""Pure-Python RUC package metadata inspector (replaces PowerShell DescribePackage)."""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from br_plc_toolchain.config.loader import REPO_ROOT


def _resolve_repo_path(value: str, repo_root: Path = REPO_ROOT) -> Path:
    path = Path(value)
    return path if path.is_absolute() else (repo_root / path)


def resolve_ruc_package_path(
    *,
    package_path: str | Path | None = None,
    project_path: str | Path | None = None,
    config: str = "",
    repo_root: Path = REPO_ROOT,
) -> Path:
    if package_path:
        return _resolve_repo_path(str(package_path), repo_root)

    if not project_path:
        return _resolve_repo_path(str(Path("Binaries") / config / "RUCPackage" / "RUCPackage.zip"), repo_root)

    resolved_project = _resolve_repo_path(str(project_path), repo_root)
    project_dir = resolved_project if resolved_project.is_dir() else resolved_project.parent
    binaries_dir = project_dir / "Binaries" / config
    if binaries_dir.exists():
        matches = sorted(
            (p for p in binaries_dir.rglob("RUCPackage.zip") if p.is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if matches:
            return matches[0]
    return project_dir / "Binaries" / config / "RUCPackage" / "RUCPackage.zip"


def resolve_transfer_pil_path(
    *,
    package_path: Path,
    transfer_pil_path: str | Path | None = None,
    repo_root: Path = REPO_ROOT,
) -> Path:
    if transfer_pil_path:
        return _resolve_repo_path(str(transfer_pil_path), repo_root)
    return package_path.parent / "Transfer.pil"


def read_transfer_policy(pil_path: Path) -> dict[str, Any]:
    report: dict[str, Any] = {
        "path": str(pil_path),
        "available": False,
        "install_mode": None,
        "install_restriction": None,
        "ignore_version": None,
    }
    if not pil_path.is_file():
        return report

    try:
        content = pil_path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return report

    transfer_match = re.search(r'Transfer\s+"[^"]+"\s*,\s*"([^"]*)"', content, re.IGNORECASE)
    if not transfer_match:
        return report

    options = transfer_match.group(1)
    for opt_match in re.finditer(r'(?P<name>[A-Za-z][A-Za-z0-9]*)=(?P<value>[^\s"]+)', options):
        name = opt_match.group("name")
        value = opt_match.group("value")
        lower_name = name.lower()
        if lower_name == "installmode":
            report["install_mode"] = value
        elif lower_name == "installrestriction":
            report["install_restriction"] = value
        elif lower_name == "ignoreversion":
            report["ignore_version"] = value == "1" or value.lower() == "true"

    report["available"] = bool(report["install_mode"])
    return report


def _xml_text(root: ET.Element, tag: str) -> str:
    child = root.find(tag)
    if child is not None and child.text is not None:
        return child.text
    # Fallback for XML with namespaces or attribute-based encoding
    for elem in root:
        local = elem.tag.split("}", 1)[-1]
        if local == tag and elem.text is not None:
            return elem.text
    attr = root.attrib.get(tag)
    return str(attr) if attr is not None else ""


def _sha256_file_upper(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def describe_ruc_package(
    *,
    package_path: str | Path | None = None,
    project_path: str | Path | None = None,
    config: str = "",
    transfer_pil_path: str | Path | None = None,
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any]:
    package = resolve_ruc_package_path(
        package_path=package_path,
        project_path=project_path,
        config=config,
        repo_root=repo_root,
    )
    if not package.is_file():
        raise FileNotFoundError(f"RUC package was not found: {package}")

    with zipfile.ZipFile(package, "r") as zf:
        entry_name = next((name for name in zf.namelist() if name == "ProjectInformation.xml"), None)
        if not entry_name:
            raise ValueError(f"ProjectInformation.xml was not found inside {package}.")
        raw_xml = zf.read(entry_name).decode("utf-8-sig", errors="replace")

    try:
        root = ET.fromstring(raw_xml)
    except ET.ParseError as exc:
        raise ValueError(f"Malformed ProjectInformation.xml inside {package}: {exc}") from exc

    local_root = root.tag.split("}", 1)[-1]
    if local_root != "ProjectInformation":
        raise ValueError(f"ProjectInformation.xml was not found inside {package}.")

    pil_path = resolve_transfer_pil_path(
        package_path=package,
        transfer_pil_path=transfer_pil_path,
        repo_root=repo_root,
    )
    transfer_policy = read_transfer_policy(pil_path)

    partition_layout = _xml_text(root, "PartitionLayout")
    partition_layout_source = "project_information" if partition_layout else "unavailable"
    partition_layout_path: str | None = None
    if not partition_layout and project_path and config:
        resolved_project = _resolve_repo_path(str(project_path), repo_root)
        project_dir = resolved_project if resolved_project.is_dir() else resolved_project.parent
        cpu_directory = package.parent.parent.name
        transfer_partition_path = (
            project_dir / "Temp" / "Transfer" / config / cpu_directory / "FDATA" / "SYSTEM" / "TOC" / "fscfg.xml"
        )
        if transfer_partition_path.is_file():
            partition_layout = _sha256_file_upper(transfer_partition_path)
            partition_layout_source = "transfer_payload_sha256"
            partition_layout_path = str(transfer_partition_path)

    xml_install_mode = _xml_text(root, "InstallationMode")
    if xml_install_mode:
        installation_mode = xml_install_mode
        installation_mode_source = "project_information"
    elif transfer_policy.get("install_mode"):
        installation_mode = str(transfer_policy["install_mode"])
        installation_mode_source = "transfer_pil"
    else:
        installation_mode = ""
        installation_mode_source = "unavailable"

    return {
        "command": "DescribePackage",
        "ok": True,
        "package_path": str(package),
        "project_information_path": "zip://ProjectInformation.xml",
        "configuration_id": _xml_text(root, "ConfigurationID"),
        "config_version": _xml_text(root, "ConfigVersion"),
        "cpu_type": _xml_text(root, "CPUType"),
        "compatible_cpu_code": _xml_text(root, "CompatibleCpuCode"),
        "order_number": _xml_text(root, "OrderNumber"),
        "runtime_type": _xml_text(root, "RuntimeType"),
        "ar_version": _xml_text(root, "ARVersion"),
        "br_module_system": _xml_text(root, "BRModuleSystem"),
        "additional_zip_file_name_prefix": _xml_text(root, "AdditionalZipFileNamePrefix"),
        "partition_layout": partition_layout,
        "partition_layout_source": partition_layout_source,
        "partition_layout_path": partition_layout_path,
        "partition_requirements": _xml_text(root, "PartitionRequirements"),
        "minimum_partition_layout": _xml_text(root, "MinimumPartitionLayout"),
        "installation_mode": installation_mode,
        "installation_mode_source": installation_mode_source,
        "required_installation_mode": _xml_text(root, "RequiredInstallationMode"),
        "transfer_policy": transfer_policy,
    }
