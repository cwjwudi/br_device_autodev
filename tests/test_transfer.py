"""Unit tests for Stage 10 RUC parsing and download safety rules using real fixtures."""

from __future__ import annotations

import unittest
from pathlib import Path

from br_plc_toolchain.errors import PlcError
from br_plc_toolchain.policy import check_download
from br_plc_toolchain.project import TargetInfo
from br_plc_toolchain.transfer import parse_project_information

FIXTURES = Path(__file__).resolve().parent / "fixtures"


class TestTransfer(unittest.TestCase):
    def test_parse_real_as6_and_as4_fixtures(self) -> None:
        as6 = parse_project_information((FIXTURES / "ProjectInformation-as6.xml").read_bytes())
        self.assertEqual(as6["configuration_id"], "base_prj_Config1")
        self.assertEqual(as6["cpu_type"], "AR000")
        self.assertEqual(as6["order_number"], "PC")
        self.assertEqual(as6["ar_version"], "6.7.8")
        self.assertTrue(as6["is_simulation"])

        as4 = parse_project_information((FIXTURES / "ProjectInformation-as4.xml").read_bytes())
        self.assertEqual(as4["configuration_id"], "SD_SMA_SCADA_DEMO_Config1")
        self.assertEqual(as4["cpu_type"], "AR000")
        self.assertEqual(as4["compatible_cpu_code"], "5APC3100.KBU2-000")
        self.assertEqual(as4["ar_version"], "J4.93")
        self.assertTrue(as4["is_simulation"])

    def test_download_policy_matrix_with_fixtures(self) -> None:
        as6_sim = parse_project_information((FIXTURES / "ProjectInformation-as6.xml").read_bytes())
        real_pkg = dict(as6_sim, cpu_type="5APC3100", order_number="5APC3100.KBU2-000", runtime_type="AR", is_simulation=False)

        arsim = TargetInfo("arsim", "127.0.0.2", "arsim")
        test_ok = TargetInfo("bench", "10.0.0.5", "test", allow_download=True)
        test_no = TargetInfo("bench0", "10.0.0.5", "test", allow_download=False)
        prod = TargetInfo("prod", "10.0.0.6", "production", allow_download=True)
        unknown = TargetInfo("u", "192.0.2.10", "unknown")

        # arsim accepts PC_any sim pkg without CPU mismatch warning (PC <-> 1A4000.00)
        warns = check_download(arsim, as6_sim, {"cpu_type": "1A4000.00", "ar_version": "6.7.8"})
        self.assertEqual(warns, [])
        # arsim still warns on a real CPU mismatch
        warns_mismatch = check_download(arsim, as6_sim, {"cpu_type": "5APC3100.KBU2-000", "ar_version": "6.7.8"})
        self.assertEqual(len(warns_mismatch), 1)

        # arsim rejects real pkg
        with self.assertRaises(PlcError) as c1:
            check_download(arsim, real_pkg, {"cpu_type": "5APC3100.KBU2-000", "ar_version": "6.7.8"})
        self.assertEqual(c1.exception.code, "POLICY_DENIED")

        # test_ok accepts matching real pkg, rejects sim pkg, rejects mismatch
        self.assertEqual(check_download(test_ok, real_pkg, {"cpu_type": "5APC3100.KBU2-000", "ar_version": "6.7.8"}), [])
        for bad_pkg, bad_probe in [
            (as6_sim, {"cpu_type": "1A4000.00", "ar_version": "6.7.8"}),
            (real_pkg, {"cpu_type": "OTHER", "ar_version": "6.7.8"}),
            (real_pkg, {"cpu_type": "5APC3100.KBU2-000", "ar_version": "9.9.9"}),
        ]:
            with self.assertRaises(PlcError):
                check_download(test_ok, bad_pkg, bad_probe)

        for denied_tgt in (test_no, prod, unknown):
            with self.assertRaises(PlcError) as cx:
                check_download(denied_tgt, real_pkg, {"cpu_type": "5APC3100.KBU2-000", "ar_version": "6.7.8"})
            self.assertEqual(cx.exception.exit_code, 3)


if __name__ == "__main__":
    unittest.main()
