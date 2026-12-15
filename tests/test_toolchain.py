"""Unit tests for Stage 3 toolchain discovery."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from br_plc_toolchain.toolchain import discover_toolchain


class TestToolchain(unittest.TestCase):
    def test_env_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            as_bin = root / "as6_bin"
            as_bin.mkdir()
            (as_bin / "BR.AS.Build.exe").write_bytes(b"")

            pvi_root = root / "pvi6"
            pvi_bin = pvi_root / "Bin"
            pvi_bin.mkdir(parents=True)
            (pvi_bin / "Pvi6Com64.dll").write_bytes(b"")
            pvit = pvi_root / "PVI" / "Tools" / "PVITransfer"
            pvit.mkdir(parents=True)
            (pvit / "PVITransfer.exe").write_bytes(b"")

            env = {
                "BR_PLC_AS6_BIN": str(as_bin),
                "BR_PLC_PVI6_BIN": str(pvi_bin),
            }
            with mock.patch.dict(os.environ, env, clear=False):
                tc = discover_toolchain(6)
            self.assertEqual(tc.family, 6)
            self.assertEqual(tc.build_exe, str(as_bin / "BR.AS.Build.exe"))
            self.assertEqual(tc.pvi_bin, str(pvi_bin))
            self.assertEqual(tc.pvi_dll, str(pvi_bin / "Pvi6Com64.dll"))
            self.assertEqual(tc.pvitransfer_exe, str(pvit / "PVITransfer.exe"))

    def test_missing_override_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = str(Path(td) / "nonexistent")
            env = {
                "BR_PLC_AS4_BIN": missing,
                "BR_PLC_PVI4_BIN": missing,
            }
            with mock.patch.dict(os.environ, env, clear=False):
                tc = discover_toolchain(4)
            self.assertIsNone(tc.build_exe)
            self.assertIsNone(tc.pvi_bin)
            self.assertIsNone(tc.pvi_dll)
            self.assertIsNone(tc.pvitransfer_exe)


if __name__ == "__main__":
    unittest.main()
