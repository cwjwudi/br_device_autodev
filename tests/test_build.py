"""Unit tests for Stage 5 build parser and AS6 511 remediation."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from br_plc_toolchain.build import (
    build_lock,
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

    def test_build_lock_busy_reports_holder_info(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td)
            with mock.patch("br_plc_toolchain.build.state_dir", return_value=sdir):
                with build_lock(timeout=1.0, owner={"project": r"C:\proj\A", "config": "SimCfg"}):
                    meta_path = sdir / "build.lock.json"
                    self.assertTrue(meta_path.is_file())
                    with self.assertRaises(PlcError) as ctx:
                        with build_lock(timeout=0.0):
                            pass
                    exc = ctx.exception
                    self.assertEqual(exc.code, "BUILD_BUSY")
                    self.assertEqual(exc.exit_code, 4)
                    self.assertIn(f"pid={os.getpid()}", exc.message)
                    self.assertIn(r"C:\proj\A", exc.message)
                    self.assertIn("SimCfg", exc.message)
                    self.assertIn("--wait-lock", exc.hint or "")
                    assert exc.data is not None
                    holder = exc.data["holder"]
                    self.assertEqual(holder["pid"], os.getpid())
                    self.assertEqual(holder["project"], r"C:\proj\A")
                    self.assertEqual(holder["config"], "SimCfg")
                    self.assertTrue(holder["pid_alive"])
                    self.assertTrue(holder["started"])
                self.assertFalse((sdir / "build.lock.json").exists())

    def test_build_lock_busy_notes_dead_holder_pid(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td)
            with mock.patch("br_plc_toolchain.build.state_dir", return_value=sdir):
                with build_lock(timeout=1.0, owner={"project": r"C:\proj\B", "config": "CfgB"}):
                    (sdir / "build.lock.json").write_text(
                        json.dumps({"pid": 999999, "project": r"C:\proj\B", "config": "CfgB", "started": "2026-12-18T00:00:00+00:00"}),
                        encoding="utf-8",
                    )
                    with mock.patch("br_plc_toolchain.build._is_pid_alive", return_value=False):
                        with self.assertRaises(PlcError) as ctx:
                            with build_lock(timeout=0.0):
                                pass
                    exc = ctx.exception
                    self.assertEqual(exc.code, "BUILD_BUSY")
                    self.assertIn("pid=999999 (not running)", exc.message)
                    self.assertIn("no longer running", exc.hint or "")
                    assert exc.data is not None
                    self.assertFalse(exc.data["holder"]["pid_alive"])

    def test_run_build_passes_wait_lock_and_rejects_negative(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            exe = root / "AS410" / "bin-en" / "BR.AS.Build.exe"
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"")
            proj = ProjectInfo(
                root=root,
                apj=root / "Demo.apj",
                family="AS4",
                configs=("Config1",),
                active_config="Config1",
                raw_config={},
                as_version="4.10",
            )
            with self.assertRaises(PlcError) as ctx:
                run_build(proj, "Config1", wait_lock=-1.0)
            self.assertEqual(ctx.exception.code, "USAGE")

            with (
                mock.patch("br_plc_toolchain.build.resolve_build_exe", return_value=exe),
                mock.patch("br_plc_toolchain.build.find_cpu_dir", return_value="PC_any"),
                mock.patch("br_plc_toolchain.build.build_lock") as lock_mock,
                mock.patch(
                    "br_plc_toolchain.build._run_process",
                    return_value=(0, "Build: 0 error(s), 0 warning(s)\n", False),
                ),
            ):
                run_build(proj, "Config1", wait_lock=180.0)
            lock_mock.assert_called_once_with(
                timeout=180.0,
                owner={"project": str(root), "config": "Config1"},
            )


if __name__ == "__main__":
    unittest.main()
