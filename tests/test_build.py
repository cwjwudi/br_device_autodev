"""Unit tests for Stage 5 build parser and AS6 511 remediation."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from br_plc_toolchain.build import (
    extract_ruc_creator_args,
    find_pc_any_hardware_id,
    parse_build_output,
    run_build,
    should_remediate_511,
)
from br_plc_toolchain.errors import PlcError
from br_plc_toolchain.project import ProjectInfo


class TestBuild(unittest.TestCase):
    def test_parse_as6_summary_and_511_condition(self) -> None:
        sample = (
            "Building configuration Config1...\n"
            "RUCPackageCreator: error 511:Missing command line option '-C'\n"
            "Build: 1 error(s), 4 security risk(s), 0 warning(s)\n"
        )
        p = parse_build_output(sample)
        self.assertEqual(p["errors"], 1)
        self.assertEqual(p["security_risks"], 4)
        self.assertEqual(p["warnings"], 0)
        self.assertEqual(len(p["diagnostics"]), 1)
        self.assertTrue(should_remediate_511("AS6", True, p))
        self.assertFalse(should_remediate_511("AS4", True, p))
        self.assertFalse(should_remediate_511("AS6", False, p))

    def test_parse_as4_summary(self) -> None:
        sample = (
            "warning 1001: unused variable\n"
            "warning 1002: implicit conversion\n"
            "Build: 0 error(s), 2 warning(s)\n"
        )
        p = parse_build_output(sample)
        self.assertEqual(p["errors"], 0)
        self.assertEqual(p["security_risks"], 0)
        self.assertEqual(p["warnings"], 2)
        self.assertEqual(len(p["diagnostics"]), 2)
        self.assertFalse(should_remediate_511("AS6", True, p))

    def test_extract_ruc_creator_args(self) -> None:
        log = (
            '2026-12-15 10:00:00 BR.AS.RUCPackageCreator.exe, Error = True. '
            'Call = BR.AS.RUCPackageCreator.exe -o "C:\\p\\RUCPackage.zip" -S "AR000" -RuntimeType "ARSim"\n'
        )
        args = extract_ruc_creator_args(log)
        self.assertEqual(args, '-o "C:\\p\\RUCPackage.zip" -S "AR000" -RuntimeType "ARSim"')

        log_with_c = (
            'BR.AS.RUCPackageCreator.exe, Error = True. '
            'Call = BR.AS.RUCPackageCreator.exe -o "x.zip" -S "AR000" -RuntimeType "ARSim" -C "1A4000.00"\n'
        )
        self.assertIsNone(extract_ruc_creator_args(log_with_c))

    def test_find_pc_any_hardware_id(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            hwx = root / "AS" / "Hardware" / "Modules" / "PC_any" / "V1" / "PC_any.hwx"
            hwx.parent.mkdir(parents=True)
            hwx.write_text(
                '<Module xmlns="http://br-automation.com/hw">'
                '<Runtime AutomationRuntime="AR000" HardwareID="1A4000.99"/>'
                "</Module>",
                encoding="utf-8",
            )
            self.assertEqual(find_pc_any_hardware_id(root), "1A4000.99")
            self.assertEqual(find_pc_any_hardware_id(root / "empty"), "1A4000.00")

    def test_run_build_rejects_non_string_config_as_version(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj = ProjectInfo(
                root=root,
                apj=root / "Demo.apj",
                family="AS4",
                configs=("Config1",),
                active_config="Config1",
                raw_config={"as_version": 410},
                as_version="4.10",
            )
            with self.assertRaises(PlcError) as ctx:
                run_build(proj, "Config1")
            self.assertEqual(ctx.exception.code, "USAGE")
            self.assertIn("as_version", ctx.exception.message)
            self.assertIn("int", ctx.exception.message)

    def test_run_build_returns_build_exe_and_as_version(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            exe_410 = root / "AS410" / "bin-en" / "BR.AS.Build.exe"
            exe_410.parent.mkdir(parents=True)
            exe_410.write_bytes(b"")

            proj = ProjectInfo(
                root=root,
                apj=root / "Demo.apj",
                family="AS4",
                configs=("Config1",),
                active_config="Config1",
                raw_config={},
                as_version="4.10",
            )

            with (
                mock.patch("br_plc_toolchain.build.resolve_build_exe", return_value=exe_410) as resolve_mock,
                mock.patch("br_plc_toolchain.build.find_cpu_dir", return_value="PC_any"),
                mock.patch("br_plc_toolchain.build.build_lock"),
                mock.patch(
                    "br_plc_toolchain.build._run_process",
                    return_value=(0, "Build: 0 error(s), 0 warning(s)\n", False),
                ),
            ):
                res = run_build(proj, "Config1", as_version="AS410")

            resolve_mock.assert_called_once_with(4, "AS410", project_version="4.10")
            self.assertEqual(res["as_version"], "4.10")
            self.assertEqual(res["build_exe"], str(exe_410))
            self.assertEqual(res["errors"], 0)


if __name__ == "__main__":
    unittest.main()
