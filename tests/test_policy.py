"""Unit tests for Stage 4 minimal safety policy."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from br_plc_toolchain.errors import PlcError
from br_plc_toolchain.policy import (
    check_download,
    check_logger_module,
    check_restart,
    check_sim,
    check_write,
)
from br_plc_toolchain.project import ProjectInfo, TargetInfo, resolve_target


class TestPolicy(unittest.TestCase):
    def _assert_denied(self, fn, *args, **kwargs) -> None:
        with self.assertRaises(PlcError) as ctx:
            fn(*args, **kwargs)
        self.assertEqual(ctx.exception.code, "POLICY_DENIED")
        self.assertEqual(ctx.exception.exit_code, 3)

    def test_write_and_restart_by_role(self) -> None:
        cases = [
            (TargetInfo("a", "127.0.0.2", "arsim"), True),
            (TargetInfo("t1", "10.0.0.1", "test", allow_write=True), True),
            (TargetInfo("t2", "10.0.0.1", "test", allow_write=False), False),
            (TargetInfo("p", "10.0.0.2", "production", allow_write=True), False),
            (TargetInfo("u", "192.0.2.10", "unknown", allow_write=True), False),
        ]
        for tgt, allowed in cases:
            if allowed:
                check_write(tgt, "gScaleTest.Input")
                check_restart(tgt)
            else:
                self._assert_denied(check_write, tgt, "gScaleTest.Input")
                self._assert_denied(check_restart, tgt)

    def test_builtin_forbidden_overrides_whitelist(self) -> None:
        tgt = TargetInfo("a", "127.0.0.2", "arsim", write_whitelist=("*",))
        for var in ("gSafetyStop", "Main:SafeIO_Out", "gPhysicalIO.Ch1", "gIOMap.x", "IOModule:Ch0"):
            self._assert_denied(check_write, tgt, var)

    def test_blacklist_and_whitelist_prefix_matching(self) -> None:
        tgt = TargetInfo(
            "t",
            "10.0.0.1",
            "test",
            allow_write=True,
            write_blacklist=("gBlocked", "Main:Secret*"),
            write_whitelist=("gAllowed",),
        )
        check_write(tgt, "gAllowed")
        check_write(tgt, "gAllowed.Sub")
        check_write(tgt, "gAllowed[0]")
        self._assert_denied(check_write, tgt, "gAllowedOther")
        self._assert_denied(check_write, tgt, "gBlocked.Field")
        self._assert_denied(check_write, tgt, "main:secret_key")

    def test_adhoc_ip_role_classification(self) -> None:
        tgt_ext = resolve_target(None, cli_ip="192.0.2.10")
        self.assertEqual(tgt_ext.role, "unknown")
        self._assert_denied(check_write, tgt_ext, "x")

        tgt_lo = resolve_target(None, cli_ip="127.0.0.9")
        self.assertEqual(tgt_lo.role, "arsim")
        check_write(tgt_lo, "x")

    def test_download_rules(self) -> None:
        sim_pkg = {"cpu_type": "AR000", "order_number": "PC", "runtime_type": "ARSim", "ar_version": "6.7.8"}
        real_pkg = {"cpu_type": "5APC3100", "order_number": "5APC3100.KBU2-000", "runtime_type": "AR", "ar_version": "J4.93"}
        probe_ok = {"cpu_type": "5APC3100.KBU2-000", "ar_version": "J4.93"}
        probe_mismatch = {"cpu_type": "OTHER", "ar_version": "K4.99"}

        arsim = TargetInfo("a", "127.0.0.2", "arsim")
        test_ok = TargetInfo("t", "10.0.0.1", "test", allow_download=True)
        test_no = TargetInfo("t0", "10.0.0.1", "test", allow_download=False)
        prod = TargetInfo("p", "10.0.0.2", "production", allow_download=True)

        # arsim + sim_pkg + mismatch -> warnings, allowed
        warns = check_download(arsim, sim_pkg, probe_mismatch)
        self.assertEqual(len(warns), 2)
        # arsim + real_pkg -> denied
        self._assert_denied(check_download, arsim, real_pkg, probe_ok)
        # test + real_pkg + match -> ok
        self.assertEqual(check_download(test_ok, real_pkg, probe_ok), [])
        # test + real_pkg + mismatch -> denied
        self._assert_denied(check_download, test_ok, real_pkg, probe_mismatch)
        # test + sim_pkg -> denied
        self._assert_denied(check_download, test_ok, sim_pkg, probe_ok)
        # test without allow_download / production -> denied
        self._assert_denied(check_download, test_no, real_pkg, probe_ok)
        self._assert_denied(check_download, prod, real_pkg, probe_ok)

    def test_pc_any_arsim_download_cpu_alias(self) -> None:
        arsim = TargetInfo("a", "127.0.0.5", "arsim")
        test_ok = TargetInfo("t", "10.0.0.1", "test", allow_download=True)

        # PC_any simulation package + ARsim HardwareID 1A4000.00 -> no CPU mismatch warning
        for ar_ver in ("B4.91", "J4.93", "6.7.8"):
            pc_sim = {"cpu_type": "AR000", "order_number": "PC", "compatible_cpu_code": "", "runtime_type": "AR Simulation", "ar_version": ar_ver}
            probe_pc = {"cpu_type": "1A4000.00", "ar_version": ar_ver}
            self.assertEqual(check_download(arsim, pc_sim, probe_pc), [])

        # Real cross-CPU mismatch on ARsim still produces a warning
        plc_sim = {"cpu_type": "AR000", "order_number": "X20CP1586", "compatible_cpu_code": "", "runtime_type": "AR Simulation", "ar_version": "B4.91"}
        warns = check_download(arsim, plc_sim, {"cpu_type": "1A4000.00", "ar_version": "B4.91"})
        self.assertEqual(len(warns), 1)
        self.assertIn("CPU mismatch", warns[0])

        pc_sim = {"cpu_type": "AR000", "order_number": "PC", "compatible_cpu_code": "", "runtime_type": "AR Simulation", "ar_version": "J4.93"}
        warns2 = check_download(arsim, pc_sim, {"cpu_type": "5APC3100.KBU2-000", "ar_version": "J4.93"})
        self.assertEqual(len(warns2), 1)
        self.assertIn("CPU mismatch", warns2[0])

        # Non-arsim target does not use ARsim alias relaxation
        pc_real = {"cpu_type": "PC", "order_number": "PC", "runtime_type": "AR", "ar_version": "J4.93"}
        self._assert_denied(check_download, test_ok, pc_real, {"cpu_type": "1A4000.00", "ar_version": "J4.93"})

    def test_sim_rules_including_as4_ip_and_freshness(self) -> None:
        self._assert_denied(check_sim, TargetInfo("t", "127.0.0.2", "test"))
        self._assert_denied(check_sim, TargetInfo("a", "192.0.2.1", "arsim"))
        check_sim(TargetInfo("a", "127.0.0.2", "arsim"))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_dir = root / "Physical" / "cp1586"
            cfg_dir.mkdir(parents=True)
            hw = cfg_dir / "Hardware.hw"
            hw.write_text('<Hardware><Parameter ID="SimulationIPAddress" Value="127.0.0.3"/></Hardware>', encoding="utf-8")
            ruc = root / "RUCPackage.zip"
            ruc.write_bytes(b"zip")
            proj = ProjectInfo(root=root, apj=root / "a.apj", family="AS4", configs=("cp1586",), active_config="cp1586")

            # IP mismatch -> denied
            self._assert_denied(check_sim, TargetInfo("a", "127.0.0.2", "arsim"), proj, "cp1586", ruc_path=ruc)
            # RUC older than Hardware.hw -> denied
            os.utime(ruc, (1000, 1000))
            os.utime(hw, (2000, 2000))
            self._assert_denied(check_sim, TargetInfo("a", "127.0.0.3", "arsim"), proj, "cp1586", ruc_path=ruc)
            # RUC newer -> allowed
            os.utime(ruc, (3000, 3000))
            check_sim(TargetInfo("a", "127.0.0.3", "arsim"), proj, "cp1586", ruc_path=ruc)

    def test_sim_as4_pc_any_requires_if3_address(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_dir = root / "Physical" / "Config1"
            cfg_dir.mkdir(parents=True)
            hw = cfg_dir / "Hardware.hw"
            proj = ProjectInfo(root=root, apj=root / "a.apj", family="AS4", configs=("Config1",), active_config="Config1")

            # SimulationIPAddress alone is ignored by AS4 PC_any ARsim; check_sim must deny and point to IF3
            hw.write_text(
                '<Hardware xmlns="http://br-automation.co.at/AS/Hardware">'
                '<Module Name="PC" Type="PC_any" Version="1.1.1.0">'
                '<Parameter ID="SimulationIPAddress" Value="127.0.0.5" />'
                "</Module></Hardware>",
                encoding="utf-8",
            )
            with self.assertRaises(PlcError) as ctx:
                check_sim(TargetInfo("a", "127.0.0.5", "arsim"), proj, "Config1")
            self.assertEqual(ctx.exception.code, "POLICY_DENIED")
            self.assertIn("IF3 InternetAddress", ctx.exception.hint or "")

            # IF3 InternetAddress matches target -> allowed
            hw.write_text(
                '<Hardware xmlns="http://br-automation.co.at/AS/Hardware">'
                '<Module Name="PC" Type="PC_any" Version="1.1.1.0">'
                '<Connector Name="IF3"><Parameter ID="InternetAddress" Value="127.0.0.5" /></Connector>'
                "</Module></Hardware>",
                encoding="utf-8",
            )
            check_sim(TargetInfo("a", "127.0.0.5", "arsim"), proj, "Config1")

    def test_logger_module_safety(self) -> None:
        check_logger_module("$arlogsys")
        check_logger_module("$arlogusr")
        self._assert_denied(check_logger_module, "$safety")
        self._assert_denied(check_logger_module, "MySafeLog")


if __name__ == "__main__":
    unittest.main()
