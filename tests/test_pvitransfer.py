"""Unit tests for Stage 6 PVITransfer runner and log parser."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

from br_plc_toolchain.pvitransfer import command_value, run

SAMPLE_PROBE_LOG = """\
PROCESS STARTED: 14-12-2026, 23:36:28
1: @START@ "C:\\temp\\probe.pil"
2: Connection "/IF=tcpip", "/IP=127.0.0.1 /COMT=2500 /AM=* /PT=11169", "WT=10"
Connection "/IF=tcpip", "/IP=127.0.0.1 /COMT=2500 /AM=* /PT=11169", "WT=10" SUCCESSFUL
3: CurrentConnection
'/IF=tcpip', '/IP=127.0.0.1 /COMT=2500 /AM=* /PT=11169'
CurrentConnection SUCCESSFUL
4: CPUType
5APC3100.KBU2-000
CPUType SUCCESSFUL
5: SSWVersion
J4.93
SSWVersion SUCCESSFUL
6: OnErrorResume
OnErrorResume SUCCESSFUL
7: PLCStatus
WarmStart
PLCStatus SUCCESSFUL
8: ClearError
ClearError SUCCESSFUL
9: @END@ "C:\\temp\\probe.pil"
PROCESS FINISHED (SUCCESS): 14-12-2026, 23:36:31
""".splitlines()


def _make_fake_pvit(tmpdir: Path, mode: str) -> Path:
    py_script = tmpdir / f"fake_{mode}.py"
    py_script.write_text(
        f"""
import sys, time
log_path = None
for a in sys.argv[1:]:
    if a.startswith("-") and a.lower().endswith(".log"):
        log_path = a[1:]
mode = {mode!r}
if log_path:
    if mode == "normal":
        open(log_path, "w").write("PROCESS FINISHED (SUCCESS): now\\n")
        sys.exit(0)
    elif mode == "hang_success":
        open(log_path, "w").write("PROCESS FINISHED (SUCCESS): now\\n")
        time.sleep(30)
    elif mode == "hang_failure":
        open(log_path, "w").write("PROCESS FINISHED (FAILURE): now\\n")
        time.sleep(30)
    elif mode == "timeout":
        open(log_path, "w").write("PROCESS STARTED: now\\n")
        time.sleep(30)
""",
        encoding="utf-8",
    )
    cmd_wrapper = tmpdir / f"fake_{mode}.cmd"
    cmd_wrapper.write_text(f'@echo off\r\n"{sys.executable}" "{py_script}" %*\r\n', encoding="utf-8")
    return cmd_wrapper


class TestPviTransfer(unittest.TestCase):
    def test_command_value_extraction(self) -> None:
        self.assertEqual(command_value(SAMPLE_PROBE_LOG, "CPUType"), "5APC3100.KBU2-000")
        self.assertEqual(command_value(SAMPLE_PROBE_LOG, "SSWVersion"), "J4.93")
        self.assertEqual(command_value(SAMPLE_PROBE_LOG, "PLCStatus"), "WarmStart")
        self.assertIsNone(command_value(SAMPLE_PROBE_LOG, "OnErrorResume"))
        self.assertIsNone(command_value(SAMPLE_PROBE_LOG, "NonExistent"))

    def test_run_four_completion_modes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)

            res_ok = run(["CPUType"], exe_override=_make_fake_pvit(root, "normal"), timeout=10.0, initial_wait_max=2.0)
            self.assertEqual(res_ok["completion"], "success")
            self.assertEqual(res_ok["exit_code"], 0)

            res_hang_ok = run(
                ["CPUType"],
                exe_override=_make_fake_pvit(root, "hang_success"),
                timeout=10.0,
                initial_wait_max=0.3,
                grace_success=0.3,
            )
            self.assertEqual(res_hang_ok["completion"], "success")

            res_hang_fail = run(
                ["CPUType"],
                exe_override=_make_fake_pvit(root, "hang_failure"),
                timeout=10.0,
                initial_wait_max=0.3,
                grace_failure=0.2,
            )
            self.assertEqual(res_hang_fail["completion"], "failure")

            res_to = run(
                ["CPUType"],
                exe_override=_make_fake_pvit(root, "timeout"),
                timeout=1.5,
                initial_wait_max=0.3,
            )
            self.assertEqual(res_to["completion"], "timeout")


if __name__ == "__main__":
    unittest.main()
