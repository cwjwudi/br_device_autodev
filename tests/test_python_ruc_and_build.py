"""Tests for pure-Python RUC package inspector and AS build runner (Phase 3.4)."""

from __future__ import annotations

import hashlib
import json
import sys
import zipfile
from pathlib import Path

import pytest

from br_plc_toolchain.services.as_build import build_as_project, parse_build_output
from br_plc_toolchain.services.ruc_package import describe_ruc_package


def _create_sample_ruc(
    zip_path: Path,
    *,
    partition_layout: str = "",
    installation_mode: str = "",
    transfer_pil_text: str | None = None,
) -> None:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    xml_text = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<ProjectInformation>\n"
        "  <ConfigurationID>Config1</ConfigurationID>\n"
        "  <ConfigVersion>1.0.0</ConfigVersion>\n"
        "  <CPUType>PC</CPUType>\n"
        "  <CompatibleCpuCode>1A4000.00</CompatibleCpuCode>\n"
        "  <OrderNumber>PC</OrderNumber>\n"
        "  <RuntimeType>ARSim</RuntimeType>\n"
        "  <ARVersion>6.7.8</ARVersion>\n"
        "  <BRModuleSystem>SAFE</BRModuleSystem>\n"
        "  <AdditionalZipFileNamePrefix>AR000</AdditionalZipFileNamePrefix>\n"
        f"  <PartitionLayout>{partition_layout}</PartitionLayout>\n"
        "  <PartitionRequirements></PartitionRequirements>\n"
        "  <MinimumPartitionLayout></MinimumPartitionLayout>\n"
        f"  <InstallationMode>{installation_mode}</InstallationMode>\n"
        "  <RequiredInstallationMode></RequiredInstallationMode>\n"
        "</ProjectInformation>\n"
    )
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("ProjectInformation.xml", xml_text.encode("utf-8"))
    if transfer_pil_text is not None:
        (zip_path.parent / "Transfer.pil").write_text(transfer_pil_text, encoding="utf-8")


def test_describe_ruc_package_reads_metadata_transfer_pil_and_fscfg_sha256(tmp_path: Path) -> None:
    proj_dir = tmp_path / "demo_proj"
    apj = proj_dir / "Demo.apj"
    apj.parent.mkdir(parents=True)
    apj.write_text("<Project />", encoding="utf-8")

    zip_path = proj_dir / "Binaries" / "Config1" / "PC" / "RUCPackage" / "RUCPackage.zip"
    _create_sample_ruc(
        zip_path,
        partition_layout="",
        installation_mode="",
        transfer_pil_text='Transfer "RUCPackage.zip", "InstallMode=Consistent InstallRestriction=AllowInitialInstallation IgnoreVersion=1"\n',
    )

    fscfg = proj_dir / "Temp" / "Transfer" / "Config1" / "PC" / "FDATA" / "SYSTEM" / "TOC" / "fscfg.xml"
    fscfg.parent.mkdir(parents=True, exist_ok=True)
    fscfg_bytes = b"<FileSystemConfig><Partition id='1'/></FileSystemConfig>"
    fscfg.write_bytes(fscfg_bytes)
    expected_hash = hashlib.sha256(fscfg_bytes).hexdigest().upper()

    info = describe_ruc_package(project_path=apj, config="Config1")
    assert info["ok"] is True
    assert info["command"] == "DescribePackage"
    assert info["configuration_id"] == "Config1"
    assert info["cpu_type"] == "PC"
    assert info["ar_version"] == "6.7.8"
    assert info["runtime_type"] == "ARSim"
    assert info["partition_layout"] == expected_hash
    assert info["partition_layout_source"] == "transfer_payload_sha256"
    assert info["partition_layout_path"] == str(fscfg)
    assert info["installation_mode"] == "Consistent"
    assert info["installation_mode_source"] == "transfer_pil"
    assert info["transfer_policy"]["available"] is True
    assert info["transfer_policy"]["ignore_version"] is True


def test_parse_build_output_handles_as4_as6_unicode_and_truncation() -> None:
    # AS6 with security risks -> ok=True, summary excluded from warning_lines
    as6_lines = [
        "Generating header files ...",
        "Warning: 变量名可能存在中文提示 warning 1234",
        "Build: 0 error(s), 4 security risk(s), 1 warning(s)",
    ]
    res6 = parse_build_output(as6_lines)
    assert res6["ok"] is True
    assert res6["parsed_errors"] == 0
    assert res6["parsed_security_risks"] == 4
    assert res6["parsed_warnings"] == 1
    assert len(res6["warning_lines"]) == 1
    assert res6["error_lines"] == []

    # AS4 with >50 errors -> truncated flag set
    as4_lines = [f"Main.st({i}): error 42: syntax error" for i in range(1, 65)]
    as4_lines.append("Build: 64 error(s), 0 warning(s)")
    res4 = parse_build_output(as4_lines)
    assert res4["ok"] is False
    assert res4["parsed_errors"] == 64
    assert res4["parsed_security_risks"] is None
    assert len(res4["error_lines"]) == 50
    assert res4["error_lines_truncated"] is True


def test_build_as_project_runs_fake_build_exe_and_isolates_log(tmp_path: Path) -> None:
    # Create a fake build_exe wrapper (.cmd) that echoes AS6 build summary
    bin_dir = tmp_path / "AS6" / "bin-en"
    bin_dir.mkdir(parents=True)
    fake_build = bin_dir / "BR.AS.Build.cmd"
    fake_build.write_text(
        "@echo off\r\n"
        "echo Building project %1 config %3\r\n"
        "echo Build: 0 error(s), 2 security risk(s), 0 warning(s)\r\n"
        "exit /b 0\r\n",
        encoding="utf-8",
    )
    registry = tmp_path / "toolchains.json"
    registry.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "default_toolchain": "as6_fake",
                "toolchains": {
                    "as6_fake": {
                        "enabled": True,
                        "family": "AS6",
                        "version": "6.7",
                        "automation_studio": {
                            "install_root": str(tmp_path / "AS6"),
                            "bin_dir": str(bin_dir),
                            "build_exe": str(fake_build),
                        },
                        "pvi": {
                            "family": "PVI6",
                            "transfer_exe": str(bin_dir / "PVITransfer.exe"),
                            "dll_dir": str(bin_dir),
                        },
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    proj_dir = tmp_path / "中文工程"
    proj_dir.mkdir(parents=True)
    apj = proj_dir / "Demo.apj"
    apj.write_text("<Project />", encoding="utf-8")

    result = build_as_project(
        project_path=apj,
        config="Config1",
        toolchain="as6_fake",
        toolchains_path=registry,
        build_ruc_package=True,
        operation_id="op123",
        generated_dir=tmp_path / "var",
    )
    assert result["ok"] is True
    assert result["parsed_errors"] == 0
    assert result["parsed_security_risks"] == 2
    assert result["parsed_warnings"] == 0
    assert result["toolchain"] == "as6_fake"
    assert result["build_ruc_package"] is True
    assert "-buildRUCPackage" in result["build_command"]
    assert Path(result["log_path"]).is_file()
    assert "op123" in result["log_path"]
