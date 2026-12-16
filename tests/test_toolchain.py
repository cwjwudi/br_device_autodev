"""Unit tests for toolchain discovery and .data/toolchain.json caching."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from br_plc_toolchain import toolchain
from br_plc_toolchain.toolchain import (
    DaemonConfig,
    ToolchainInfo,
    discover_all,
    discover_toolchain,
    load_daemon_config,
    toolchain_config_path,
)


class TestToolchain(unittest.TestCase):
    def test_default_config_path_in_dot_data(self) -> None:
        cfg_path = toolchain_config_path()
        self.assertEqual(cfg_path.name, "toolchain.json")
        self.assertEqual(cfg_path.parent.name, ".data")
        self.assertEqual(cfg_path.parent.parent, Path(toolchain.__file__).resolve().parents[2])

    def test_first_run_writes_config_and_second_run_uses_cache(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_path = root / ".data" / "toolchain.json"

            as6_bin = root / "BRAutomation" / "AS6" / "bin-en"
            as6_bin.mkdir(parents=True)
            build_exe = as6_bin / "BR.AS.Build.exe"
            build_exe.write_bytes(b"")

            pvi6_root = root / "BRAutomation" / "PVI6"
            pvi6_bin = pvi6_root / "Bin"
            pvi6_bin.mkdir(parents=True)
            pvi6_dll = pvi6_bin / "Pvi6Com64.dll"
            pvi6_dll.write_bytes(b"")
            pvit = pvi6_root / "PVI" / "Tools" / "PVITransfer"
            pvit.mkdir(parents=True)
            pvit_exe = pvit / "PVITransfer.exe"
            pvit_exe.write_bytes(b"")

            tc4 = ToolchainInfo(4, None, None, None, None)
            tc6 = ToolchainInfo(6, str(build_exe), str(pvi6_bin), str(pvi6_dll), str(pvit_exe))

            with (
                mock.patch("br_plc_toolchain.toolchain.toolchain_config_path", return_value=cfg_path),
                mock.patch(
                    "br_plc_toolchain.toolchain._scan_toolchain",
                    side_effect=lambda fam: tc4 if fam == 4 else tc6,
                ) as scan_mock,
            ):
                first = discover_toolchain(6)
                self.assertEqual(first, tc6)
                self.assertTrue(cfg_path.is_file())
                self.assertEqual(scan_mock.call_count, 2)

                # Second call should use cached .data/toolchain.json without scanning
                scan_mock.reset_mock()
                second = discover_toolchain(6)
                self.assertEqual(second, tc6)
                self.assertEqual(scan_mock.call_count, 0)

                # If cached file disappears on disk, it should automatically re-scan and rewrite
                build_exe.unlink()
                tc6_updated = ToolchainInfo(6, None, str(pvi6_bin), str(pvi6_dll), str(pvit_exe))
                scan_mock.side_effect = lambda fam: tc4 if fam == 4 else tc6_updated
                third = discover_toolchain(6)
                self.assertEqual(third, tc6_updated)
                self.assertGreaterEqual(scan_mock.call_count, 1)

                saved = json.loads(cfg_path.read_text(encoding="utf-8"))
                self.assertIsNone(saved["as6"]["build_exe"])

    def test_corrupt_config_triggers_rescan_and_refresh_forces_rescan(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_path = root / ".data" / "toolchain.json"
            cfg_path.parent.mkdir(parents=True)
            cfg_path.write_text("{bad json", encoding="utf-8")

            tc4 = ToolchainInfo(4, None, None, None, None)
            tc6 = ToolchainInfo(6, None, None, None, None)

            with (
                mock.patch("br_plc_toolchain.toolchain.toolchain_config_path", return_value=cfg_path),
                mock.patch(
                    "br_plc_toolchain.toolchain._scan_toolchain",
                    side_effect=lambda fam: tc4 if fam == 4 else tc6,
                ) as scan_mock,
            ):
                res = discover_all()
                self.assertEqual(res["as4"]["family"], 4)
                self.assertEqual(res["as6"]["family"], 6)
                self.assertEqual(scan_mock.call_count, 2)

                scan_mock.reset_mock()
                discover_all(refresh=True)
                self.assertEqual(scan_mock.call_count, 2)

    def test_registry_uninstall_and_app_paths_discovery(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            as4_root = root / "CustomAS4"
            as4_bin = as4_root / "AS412" / "bin-en"
            as4_bin.mkdir(parents=True)
            build4 = as4_bin / "BR.AS.Build.exe"
            build4.write_bytes(b"")

            pvi4_bin = as4_root / "PVI" / "V4.12" / "Bin"
            pvi4_bin.mkdir(parents=True)
            dll4 = pvi4_bin / "PviCom64.dll"
            dll4.write_bytes(b"")

            with (
                mock.patch("br_plc_toolchain.toolchain._read_uninstall_locations", return_value=[as4_root]),
                mock.patch("br_plc_toolchain.toolchain._read_app_path_reg", return_value=pvi4_bin),
            ):
                tc = toolchain._scan_toolchain(4)
                self.assertEqual(tc.build_exe, str(build4))
                self.assertEqual(tc.pvi_bin, str(pvi4_bin))
                self.assertEqual(tc.pvi_dll, str(dll4))

    def test_daemon_config_defaults_migration_and_preservation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_path = root / ".data" / "toolchain.json"

            tc4 = ToolchainInfo(4, None, None, None, None)
            tc6 = ToolchainInfo(6, None, None, None, None)

            with (
                mock.patch("br_plc_toolchain.toolchain.toolchain_config_path", return_value=cfg_path),
                mock.patch(
                    "br_plc_toolchain.toolchain._scan_toolchain",
                    side_effect=lambda fam: tc4 if fam == 4 else tc6,
                ),
            ):
                # First run writes default daemon settings into .data/toolchain.json
                discover_toolchain(6)
                saved = json.loads(cfg_path.read_text(encoding="utf-8"))
                self.assertEqual(saved["daemon"], {"no_daemon": False, "idle_timeout": 900})
                self.assertEqual(load_daemon_config(), DaemonConfig(no_daemon=False, idle_timeout=900.0))

                # User modifies daemon settings; refresh must preserve them
                saved["daemon"] = {"no_daemon": True, "idle_timeout": 120}
                cfg_path.write_text(json.dumps(saved, indent=2), encoding="utf-8")
                self.assertEqual(load_daemon_config(), DaemonConfig(no_daemon=True, idle_timeout=120.0))

                discover_all(refresh=True)
                after_refresh = json.loads(cfg_path.read_text(encoding="utf-8"))
                self.assertEqual(after_refresh["daemon"], {"no_daemon": True, "idle_timeout": 120})

                # Legacy toolchain.json missing `daemon` gets defaults backfilled automatically
                del after_refresh["daemon"]
                cfg_path.write_text(json.dumps(after_refresh, indent=2), encoding="utf-8")
                discover_toolchain(6)
                migrated = json.loads(cfg_path.read_text(encoding="utf-8"))
                self.assertEqual(migrated["daemon"], {"no_daemon": False, "idle_timeout": 900})


if __name__ == "__main__":
    unittest.main()
