"""Unit tests for Stage 7 ARsim record ownership and cleanup logic."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from br_plc_toolchain.errors import PlcError
from br_plc_toolchain.sim import sim_status, sim_stop


class TestSim(unittest.TestCase):
    def test_stop_refuses_mismatched_exe(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td)
            (sdir / "127.0.0.2.json").write_text(
                json.dumps({"ip": "127.0.0.2", "pid": 9999, "exe": r"C:\expected\ar000loader.exe"}),
                encoding="utf-8",
            )
            killed: list[int] = []
            with self.assertRaises(PlcError) as ctx:
                sim_stop(
                    "127.0.0.2",
                    state_dir=sdir,
                    image_fn=lambda pid: r"C:\other\unrelated.exe",
                    kill_fn=lambda pid: killed.append(pid),
                    port_fn=lambda ip, port, to: False,
                )
            self.assertEqual(ctx.exception.code, "POLICY_DENIED")
            self.assertEqual(killed, [])
            self.assertTrue((sdir / "127.0.0.2.json").exists())

    def test_stop_kills_matching_exe_and_deletes_record(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td)
            (sdir / "127.0.0.2.json").write_text(
                json.dumps({"ip": "127.0.0.2", "pid": 4321, "exe": r"C:\Sim\runtime\ar000loader.exe"}),
                encoding="utf-8",
            )
            killed: list[int] = []
            res = sim_stop(
                "127.0.0.2",
                state_dir=sdir,
                image_fn=lambda pid: r"c:\sim\runtime\ar000loader.exe",
                kill_fn=lambda pid: killed.append(pid),
                port_fn=lambda ip, port, to: False,
            )
            self.assertTrue(res["stopped"])
            self.assertEqual(killed, [4321])
            self.assertFalse((sdir / "127.0.0.2.json").exists())

    def test_stop_missing_record_returns_ok(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            res = sim_stop("127.0.0.9", state_dir=Path(td))
            self.assertFalse(res["stopped"])

    def test_status_cleans_stale_records(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td)
            (sdir / "127.0.0.2.json").write_text(
                json.dumps({"ip": "127.0.0.2", "pid": 111, "exe": r"C:\a\ar000loader.exe", "family": "AS6"}),
                encoding="utf-8",
            )
            (sdir / "127.0.0.3.json").write_text(
                json.dumps({"ip": "127.0.0.3", "pid": 222, "exe": r"C:\b\ar000loader.exe", "family": "AS4"}),
                encoding="utf-8",
            )
            st = sim_status(
                state_dir=sdir,
                image_fn=lambda pid: r"C:\a\ar000loader.exe" if pid == 111 else None,
                port_fn=lambda ip, port, to: ip == "127.0.0.2",
            )
            self.assertEqual(st["cleaned"], 1)
            self.assertEqual(len(st["instances"]), 1)
            self.assertEqual(st["instances"][0]["ip"], "127.0.0.2")
            self.assertTrue(st["instances"][0]["listening"])
            self.assertFalse((sdir / "127.0.0.3.json").exists())


if __name__ == "__main__":
    unittest.main()
