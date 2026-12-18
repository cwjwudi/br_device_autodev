"""Unit tests for toolchain discovery and .data/toolchain.json caching."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from br_plc_toolchain import toolchain
from br_plc_toolchain.errors import PlcError
from br_plc_toolchain.toolchain import (
    DaemonConfig,
    ToolchainInfo,
    discover_all,
    discover_toolchain,
    load_daemon_config,
    resolve_build_exe,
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
                err = io.StringIO()
                with redirect_stderr(err):
                    res = discover_all()
                self.assertEqual(res["as4"]["family"], 4)
                self.assertEqual(res["as6"]["family"], 6)
                self.assertEqual(scan_mock.call_count, 2)

                bak_path = cfg_path.with_name("toolchain.json.bak")
                self.assertTrue(bak_path.is_file())
                self.assertEqual(bak_path.read_text(encoding="utf-8"), "{bad json")
                self.assertIn("warning:", err.getvalue())
                self.assertIn("toolchain.json.bak", err.getvalue())

                scan_mock.reset_mock()
                err2 = io.StringIO()
                with redirect_stderr(err2):
                    discover_all(refresh=True)
                self.assertEqual(scan_mock.call_count, 2)
                self.assertEqual(err2.getvalue(), "")

    def test_utf8_bom_config_is_loaded_and_preserves_daemon(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_path = root / ".data" / "toolchain.json"
            cfg_path.parent.mkdir(parents=True)

            exe_410 = root / "AS410" / "bin-en" / "BR.AS.Build.exe"
            exe_410.parent.mkdir(parents=True)
            exe_410.write_bytes(b"")

            payload = {
                "version": 1,
                "daemon": {"no_daemon": True, "idle_timeout": 120},
                "as4": {
                    "family": 4,
                    "build_exe": str(exe_410),
                    "pvi_bin": None,
                    "pvi_dll": None,
                    "pvitransfer_exe": None,
                    "builds": {"4.10": str(exe_410)},
                },
                "as6": {
                    "family": 6,
                    "build_exe": None,
                    "pvi_bin": None,
                    "pvi_dll": None,
                    "pvitransfer_exe": None,
                    "builds": {},
                },
            }
            # Simulate Windows PowerShell 5.1 Set-Content -Encoding utf8 (UTF-8 with BOM)
            cfg_path.write_text(json.dumps(payload, indent=2), encoding="utf-8-sig")
            self.assertTrue(cfg_path.read_bytes().startswith(b"\xef\xbb\xbf"))

            tc4 = ToolchainInfo(4, str(exe_410), None, None, None, {"4.10": str(exe_410)})
            tc6 = ToolchainInfo(6, None, None, None, None)

            with (
                mock.patch("br_plc_toolchain.toolchain.toolchain_config_path", return_value=cfg_path),
                mock.patch(
                    "br_plc_toolchain.toolchain._scan_toolchain",
                    side_effect=lambda fam: tc4 if fam == 4 else tc6,
                ) as scan_mock,
            ):
                err = io.StringIO()
                with redirect_stderr(err):
                    self.assertEqual(load_daemon_config(), DaemonConfig(no_daemon=True, idle_timeout=120.0))
                    loaded = discover_toolchain(4)
                self.assertEqual(loaded, tc4)
                self.assertEqual(scan_mock.call_count, 0)
                self.assertEqual(err.getvalue(), "")
                self.assertFalse(cfg_path.with_name("toolchain.json.bak").exists())

                # Refresh on BOM file should still preserve daemon settings
                discover_all(refresh=True)
                after_refresh = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
                self.assertEqual(after_refresh["daemon"], {"no_daemon": True, "idle_timeout": 120})

    def test_load_daemon_config_warns_without_overwriting_corrupt_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_path = root / ".data" / "toolchain.json"
            cfg_path.parent.mkdir(parents=True)
            cfg_path.write_text("{corrupt", encoding="utf-8")

            with mock.patch("br_plc_toolchain.toolchain.toolchain_config_path", return_value=cfg_path):
                err = io.StringIO()
                with redirect_stderr(err):
                    daemon_cfg = load_daemon_config()
                self.assertEqual(daemon_cfg, DaemonConfig())
                self.assertIn("warning:", err.getvalue())
                self.assertEqual(cfg_path.read_text(encoding="utf-8"), "{corrupt")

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

    def test_multi_version_as4_discovery_and_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_path = root / ".data" / "toolchain.json"

            # AS4.12 under one root, AS4.10 under another root
            root_412 = root / "ProgramFiles" / "BRAutomation4"
            exe_412 = root_412 / "AS412" / "bin-en" / "BR.AS.Build.exe"
            exe_412.parent.mkdir(parents=True)
            exe_412.write_bytes(b"")

            root_410 = root / "BrAutomation"
            exe_410 = root_410 / "AS410" / "bin-en" / "BR.AS.Build.exe"
            exe_410.parent.mkdir(parents=True)
            exe_410.write_bytes(b"")

            with (
                mock.patch("br_plc_toolchain.toolchain.toolchain_config_path", return_value=cfg_path),
                mock.patch(
                    "br_plc_toolchain.toolchain._read_uninstall_locations",
                    side_effect=lambda prefix: [root_412, root_410] if "4" in prefix else [],
                ),
                mock.patch("br_plc_toolchain.toolchain._read_app_path_reg", return_value=None),
            ):
                tc4 = toolchain._scan_toolchain(4)
                self.assertEqual(tc4.builds.get("4.10"), str(exe_410))
                self.assertEqual(tc4.builds.get("4.12"), str(exe_412))
                self.assertEqual(tc4.build_exe, str(exe_412))

                self.assertEqual(resolve_build_exe(4, "4.10"), exe_410)
                self.assertEqual(resolve_build_exe(4, "AS412"), exe_412)

                # Missing minor version must refuse silent fallback and report installed versions
                with self.assertRaises(PlcError) as ctx:
                    resolve_build_exe(4, "4.9")
                self.assertEqual(ctx.exception.code, "TOOLCHAIN_NOT_FOUND")
                hint = ctx.exception.hint or ""
                self.assertIn("4.10", hint)
                self.assertIn("4.12", hint)
                self.assertNotIn("--as-version 4.12", hint)
                self.assertIn("upgrade", hint.lower())

                # When project .apj version is installed, hint recommends .apj version instead of highest
                with self.assertRaises(PlcError) as ctx_proj:
                    resolve_build_exe(4, "4.9", project_version="4.10")
                self.assertEqual(ctx_proj.exception.code, "TOOLCHAIN_NOT_FOUND")
                hint_proj = ctx_proj.exception.hint or ""
                self.assertIn("--as-version 4.10", hint_proj)
                self.assertNotIn("--as-version 4.12", hint_proj)

                # AS4 major-only version is rejected as USAGE
                for raw_major in ("4", "AS4"):
                    with self.assertRaises(PlcError) as ctx_major:
                        resolve_build_exe(4, raw_major)
                    self.assertEqual(ctx_major.exception.code, "USAGE")
                    self.assertIn("minor version", ctx_major.exception.message.lower())

                # Cross-family override rejected as USAGE
                with self.assertRaises(PlcError) as ctx2:
                    resolve_build_exe(4, "6.5")
                self.assertEqual(ctx2.exception.code, "USAGE")

    def test_resolve_build_exe_auto_refreshes_cache_for_newly_installed_as410(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_path = root / ".data" / "toolchain.json"

            exe_412 = root / "AS412" / "bin-en" / "BR.AS.Build.exe"
            exe_412.parent.mkdir(parents=True)
            exe_412.write_bytes(b"")

            exe_410 = root / "AS410" / "bin-en" / "BR.AS.Build.exe"
            exe_410.parent.mkdir(parents=True)
            exe_410.write_bytes(b"")

            tc4_old = ToolchainInfo(4, str(exe_412), None, None, None, {"4.12": str(exe_412)})
            tc4_new = ToolchainInfo(4, str(exe_412), None, None, None, {"4.10": str(exe_410), "4.12": str(exe_412)})
            tc6 = ToolchainInfo(6, None, None, None, None)

            scan_state = {"has_410": False}

            def fake_scan(fam: int) -> ToolchainInfo:
                if fam == 6:
                    return tc6
                return tc4_new if scan_state["has_410"] else tc4_old

            with (
                mock.patch("br_plc_toolchain.toolchain.toolchain_config_path", return_value=cfg_path),
                mock.patch("br_plc_toolchain.toolchain._scan_toolchain", side_effect=fake_scan),
            ):
                # Prime cache with only AS4.12
                discover_toolchain(4)
                # User installs AS4.10 later
                scan_state["has_410"] = True
                self.assertEqual(resolve_build_exe(4, "4.10"), exe_410)

    def test_as4_registry_v_prefix_discovery(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            root_412 = root / "CustomAS412"
            exe_412 = root_412 / "AS412" / "bin-en" / "BR.AS.Build.exe"
            exe_412.parent.mkdir(parents=True)
            exe_412.write_bytes(b"")

            root_410 = root / "CustomAS410"
            exe_410 = root_410 / "AS410" / "bin-en" / "BR.AS.Build.exe"
            exe_410.parent.mkdir(parents=True)
            exe_410.write_bytes(b"")

            def fake_uninstall(prefix: str) -> list[Path]:
                if prefix == "Automation Studio 4":
                    return [root_412]
                if prefix == "Automation Studio V4":
                    return [root_410, root_412]
                return []

            with (
                mock.patch("br_plc_toolchain.toolchain._read_uninstall_locations", side_effect=fake_uninstall) as uninst_mock,
                mock.patch("br_plc_toolchain.toolchain._read_app_path_reg", return_value=None),
            ):
                best, builds = toolchain._find_build_exes(4)
                self.assertEqual(builds.get("4.10"), exe_410)
                self.assertEqual(builds.get("4.12"), exe_412)
                self.assertEqual(best, exe_412)
                called_prefixes = [call.args[0] for call in uninst_mock.call_args_list]
                self.assertIn("Automation Studio 4", called_prefixes)
                self.assertIn("Automation Studio V4", called_prefixes)


if __name__ == "__main__":
    unittest.main()
