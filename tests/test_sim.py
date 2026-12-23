"""Unit tests for Stage 7 ARsim record ownership and cleanup logic."""

from __future__ import annotations

import ctypes
import json
import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from br_plc_toolchain import sim
from br_plc_toolchain.errors import PlcError
from br_plc_toolchain.project import ProjectInfo, TargetInfo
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

    def test_failed_start_can_be_retried_but_foreign_dir_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ruc = root / "Binaries" / "Config1" / "PC" / "RUCPackage" / "RUCPackage.zip"
            ruc.parent.mkdir(parents=True)
            ruc.write_bytes(b"zip")
            (root / "Physical" / "Config1" / "PC").mkdir(parents=True)
            (root / "Physical" / "Config1" / "PC" / "Cpu.pkg").write_text("<Cpu/>", encoding="utf-8")
            proj = ProjectInfo(root=root, apj=root / "a.apj", family="AS4", configs=("Config1",), active_config="Config1")
            target = TargetInfo("arsim", "127.0.0.4", "arsim")
            install_dir = root / "Temp" / "Simulation" / "plc-cli" / "127.0.0.4"
            failed = {"completion": "failure", "log_path": "job.log", "lines": []}

            with mock.patch.object(sim, "check_sim"), mock.patch.object(
                sim, "_read_ruc_package_info", return_value={"is_simulation": True}
            ), mock.patch.object(sim, "is_port_listening", return_value=False), mock.patch.object(
                sim.pvitransfer, "run", return_value=failed
            ) as run:
                for _ in range(2):
                    with self.assertRaises(PlcError) as ctx:
                        sim.sim_start(proj, "Config1", target)
                    self.assertEqual(ctx.exception.code, "PVITRANSFER_FAILED")
                    self.assertTrue((install_dir / "plc-cli-sim.json").is_file())
                self.assertEqual(run.call_count, 2)

                (install_dir / "plc-cli-sim.json").unlink()
                with self.assertRaises(PlcError) as ctx:
                    sim.sim_start(proj, "Config1", target)
                self.assertEqual(ctx.exception.code, "USAGE")
                self.assertEqual(run.call_count, 2)

    def test_sim_start_passes_simulation_ip_only_for_as6(self) -> None:
        for family, ip, expect_flag in (("AS4", "127.0.0.5", False), ("AS6", "127.0.0.7", True)):
            with self.subTest(family=family), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                state_dir = root / "state"
                state_dir.mkdir()
                ruc = root / "Binaries" / "Config1" / "PC" / "RUCPackage" / "RUCPackage.zip"
                ruc.parent.mkdir(parents=True)
                ruc.write_bytes(b"zip")
                (root / "Physical" / "Config1" / "PC").mkdir(parents=True)
                (root / "Physical" / "Config1" / "PC" / "Cpu.pkg").write_text("<Cpu/>", encoding="utf-8")
                proj = ProjectInfo(root=root, apj=root / "a.apj", family=family, configs=("Config1",), active_config="Config1")
                target = TargetInfo("arsim", ip, "arsim")

                def fake_pvit_run(*args, **kwargs):
                    loader = root / "Temp" / "Simulation" / "plc-cli" / ip / "runtime" / "ar000loader.exe"
                    loader.write_bytes(b"exe")
                    return {"completion": "success", "log_path": "job.log", "lines": []}

                fake_proc = mock.Mock(pid=12345)
                fake_proc.poll.return_value = None
                listen_states = iter([False, True])

                with mock.patch.object(sim, "check_sim"), mock.patch.object(
                    sim, "_read_ruc_package_info", return_value={"is_simulation": True}
                ), mock.patch.object(
                    sim, "is_port_listening", side_effect=lambda *a, **k: next(listen_states)
                ), mock.patch.object(
                    sim.pvitransfer, "run", side_effect=fake_pvit_run
                ), mock.patch.object(
                    sim.subprocess, "Popen", return_value=fake_proc
                ) as popen, mock.patch.object(
                    sim, "record_path_for", return_value=state_dir / f"{ip}.json"
                ):
                    sim.sim_start(proj, "Config1", target)

                cmd = popen.call_args.args[0]
                self.assertIn("-s", cmd)
                if expect_flag:
                    self.assertIn(f"-simulationIP={ip}", cmd)
                else:
                    self.assertFalse(any(a.startswith("-simulationIP=") for a in cmd), cmd)

    def test_sim_start_occupied_port_hint_for_as4(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ruc = root / "Binaries" / "Config1" / "PC" / "RUCPackage" / "RUCPackage.zip"
            ruc.parent.mkdir(parents=True)
            ruc.write_bytes(b"zip")
            (root / "Physical" / "Config1" / "PC").mkdir(parents=True)
            (root / "Physical" / "Config1" / "PC" / "Cpu.pkg").write_text("<Cpu/>", encoding="utf-8")
            proj = ProjectInfo(root=root, apj=root / "a.apj", family="AS4", configs=("Config1",), active_config="Config1")
            target = TargetInfo("arsim", "127.0.0.1", "arsim")

            with mock.patch.object(sim, "check_sim"), mock.patch.object(
                sim, "_read_ruc_package_info", return_value={"is_simulation": True}
            ), mock.patch.object(sim, "is_port_listening", return_value=True), mock.patch.object(
                sim, "_load_record", return_value=None
            ), mock.patch.object(
                sim, "list_tcp_listeners", return_value=[("127.0.0.1", 4321)]
            ), mock.patch.object(
                sim, "query_process_image", return_value=None
            ):
                with self.assertRaises(PlcError) as ctx:
                    sim.sim_start(proj, "Config1", target)
                self.assertEqual(ctx.exception.code, "SIM_IP_OCCUPIED")
                self.assertIn("IF3 InternetAddress", ctx.exception.hint or "")
                self.assertIn("127.0.0.1:11169, PID 4321", ctx.exception.hint or "")

    def test_sim_start_occupied_port_wildcard_hint_for_as6(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ruc = root / "Binaries" / "Config1" / "PC" / "RUCPackage" / "RUCPackage.zip"
            ruc.parent.mkdir(parents=True)
            ruc.write_bytes(b"zip")
            (root / "Physical" / "Config1" / "PC").mkdir(parents=True)
            (root / "Physical" / "Config1" / "PC" / "Cpu.pkg").write_text("<Cpu/>", encoding="utf-8")
            proj = ProjectInfo(root=root, apj=root / "a.apj", family="AS6", configs=("Config1",), active_config="Config1")
            target = TargetInfo("arsim", "127.0.0.2", "arsim")

            with mock.patch.object(sim, "check_sim"), mock.patch.object(
                sim, "_read_ruc_package_info", return_value={"is_simulation": True}
            ), mock.patch.object(sim, "is_port_listening", return_value=True), mock.patch.object(
                sim, "_load_record", return_value=None
            ), mock.patch.object(
                sim, "list_tcp_listeners", return_value=[("0.0.0.0", 4321)]
            ), mock.patch.object(
                sim, "query_process_image", return_value=r"C:\BR\ar000loader.exe"
            ):
                with self.assertRaises(PlcError) as ctx:
                    sim.sim_start(proj, "Config1", target)
                exc = ctx.exception
                self.assertEqual(exc.code, "SIM_IP_OCCUPIED")
                self.assertEqual(exc.exit_code, 4)
                hint = exc.hint or ""
                self.assertIn("Wildcard listener", hint)
                self.assertIn("0.0.0.0:11169", hint)
                self.assertIn("PID 4321", hint)
                self.assertIn(r"C:\BR\ar000loader.exe", hint)
                self.assertIn("127.x", hint)
                self.assertNotIn("Choose another 127.x", hint)
                self.assertNotIn("another 127.x", hint.lower())
                self.assertEqual(
                    exc.data,
                    {
                        "listeners": [
                            {
                                "local_ip": "0.0.0.0",
                                "local_port": 11169,
                                "pid": 4321,
                                "exe": r"C:\BR\ar000loader.exe",
                            }
                        ]
                    },
                )

    def test_sim_start_occupied_port_wildcard_hint_for_as4(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ruc = root / "Binaries" / "Config1" / "PC" / "RUCPackage" / "RUCPackage.zip"
            ruc.parent.mkdir(parents=True)
            ruc.write_bytes(b"zip")
            (root / "Physical" / "Config1" / "PC").mkdir(parents=True)
            (root / "Physical" / "Config1" / "PC" / "Cpu.pkg").write_text("<Cpu/>", encoding="utf-8")
            proj = ProjectInfo(root=root, apj=root / "a.apj", family="AS4", configs=("Config1",), active_config="Config1")
            target = TargetInfo("arsim", "127.0.0.2", "arsim")

            with mock.patch.object(sim, "check_sim"), mock.patch.object(
                sim, "_read_ruc_package_info", return_value={"is_simulation": True}
            ), mock.patch.object(sim, "is_port_listening", return_value=True), mock.patch.object(
                sim, "_load_record", return_value=None
            ), mock.patch.object(
                sim, "list_tcp_listeners", return_value=[("0.0.0.0", 4321)]
            ), mock.patch.object(
                sim, "query_process_image", return_value=None
            ):
                with self.assertRaises(PlcError) as ctx:
                    sim.sim_start(proj, "Config1", target)
                exc = ctx.exception
                self.assertEqual(exc.code, "SIM_IP_OCCUPIED")
                hint = exc.hint or ""
                self.assertIn("Wildcard listener", hint)
                self.assertIn("0.0.0.0:11169, PID 4321", hint)
                self.assertIn("will not bypass it", hint)
                self.assertIn("IF3 InternetAddress", hint)

    def test_sim_start_occupied_port_wildcard_and_exact_prefers_wildcard_warning(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ruc = root / "Binaries" / "Config1" / "PC" / "RUCPackage" / "RUCPackage.zip"
            ruc.parent.mkdir(parents=True)
            ruc.write_bytes(b"zip")
            (root / "Physical" / "Config1" / "PC").mkdir(parents=True)
            (root / "Physical" / "Config1" / "PC" / "Cpu.pkg").write_text("<Cpu/>", encoding="utf-8")
            proj = ProjectInfo(root=root, apj=root / "a.apj", family="AS6", configs=("Config1",), active_config="Config1")
            target = TargetInfo("arsim", "127.0.0.2", "arsim")

            with mock.patch.object(sim, "check_sim"), mock.patch.object(
                sim, "_read_ruc_package_info", return_value={"is_simulation": True}
            ), mock.patch.object(sim, "is_port_listening", return_value=True), mock.patch.object(
                sim, "_load_record", return_value=None
            ), mock.patch.object(
                sim, "list_tcp_listeners", return_value=[("127.0.0.2", 5678), ("0.0.0.0", 4321)]
            ), mock.patch.object(
                sim, "query_process_image", return_value=None
            ):
                with self.assertRaises(PlcError) as ctx:
                    sim.sim_start(proj, "Config1", target)
                exc = ctx.exception
                self.assertEqual(exc.code, "SIM_IP_OCCUPIED")
                hint = exc.hint or ""
                self.assertIn("Wildcard listener", hint)
                self.assertIn("also bound: 127.0.0.2:11169, PID 5678", hint)
                self.assertNotIn("another 127.x", hint.lower())
                assert exc.data is not None
                self.assertEqual(len(exc.data["listeners"]), 2)

    def test_sim_start_occupied_port_exact_hint_for_as6(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ruc = root / "Binaries" / "Config1" / "PC" / "RUCPackage" / "RUCPackage.zip"
            ruc.parent.mkdir(parents=True)
            ruc.write_bytes(b"zip")
            (root / "Physical" / "Config1" / "PC").mkdir(parents=True)
            (root / "Physical" / "Config1" / "PC" / "Cpu.pkg").write_text("<Cpu/>", encoding="utf-8")
            proj = ProjectInfo(root=root, apj=root / "a.apj", family="AS6", configs=("Config1",), active_config="Config1")
            target = TargetInfo("arsim", "127.0.0.1", "arsim")

            with mock.patch.object(sim, "check_sim"), mock.patch.object(
                sim, "_read_ruc_package_info", return_value={"is_simulation": True}
            ), mock.patch.object(sim, "is_port_listening", return_value=True), mock.patch.object(
                sim, "_load_record", return_value=None
            ), mock.patch.object(
                sim, "list_tcp_listeners", return_value=[("127.0.0.1", 5678)]
            ), mock.patch.object(
                sim, "query_process_image", return_value=None
            ):
                with self.assertRaises(PlcError) as ctx:
                    sim.sim_start(proj, "Config1", target)
                exc = ctx.exception
                self.assertEqual(exc.code, "SIM_IP_OCCUPIED")
                self.assertIn("Choose another 127.x IP", exc.hint or "")
                self.assertIn("127.0.0.1:11169, PID 5678", exc.hint or "")

    def test_sim_start_occupied_port_listener_query_failure_degrades_gracefully(self) -> None:
        for case, patch_kwargs in (
            ("raises", {"side_effect": OSError("access denied")}),
            ("returns_none", {"return_value": None}),
        ):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                ruc = root / "Binaries" / "Config1" / "PC" / "RUCPackage" / "RUCPackage.zip"
                ruc.parent.mkdir(parents=True)
                ruc.write_bytes(b"zip")
                (root / "Physical" / "Config1" / "PC").mkdir(parents=True)
                (root / "Physical" / "Config1" / "PC" / "Cpu.pkg").write_text("<Cpu/>", encoding="utf-8")
                proj = ProjectInfo(root=root, apj=root / "a.apj", family="AS6", configs=("Config1",), active_config="Config1")
                target = TargetInfo("arsim", "127.0.0.2", "arsim")

                with mock.patch.object(sim, "check_sim"), mock.patch.object(
                    sim, "_read_ruc_package_info", return_value={"is_simulation": True}
                ), mock.patch.object(sim, "is_port_listening", return_value=True), mock.patch.object(
                    sim, "_load_record", return_value=None
                ), mock.patch.object(sim, "list_tcp_listeners", **patch_kwargs):
                    with self.assertRaises(PlcError) as ctx:
                        sim.sim_start(proj, "Config1", target)
                    exc = ctx.exception
                    self.assertEqual(exc.code, "SIM_IP_OCCUPIED")
                    self.assertEqual(exc.hint, "Choose another 127.x IP or stop the conflicting process manually")
                    self.assertIsNone(exc.data)

    @unittest.skipUnless(hasattr(ctypes, "windll"), "Windows only")
    def test_list_tcp_listeners_finds_loopback_socket(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            port = srv.getsockname()[1]
            listeners = sim.list_tcp_listeners(port)
            self.assertIsNotNone(listeners)
            assert listeners is not None
            self.assertIn(("127.0.0.1", os.getpid()), listeners)

    def test_sim_start_loader_exited_reports_exit_code_and_diagnostics(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ruc = root / "Binaries" / "Config1" / "PC" / "RUCPackage" / "RUCPackage.zip"
            ruc.parent.mkdir(parents=True)
            ruc.write_bytes(b"zip")
            (root / "Physical" / "Config1" / "PC").mkdir(parents=True)
            (root / "Physical" / "Config1" / "PC" / "Cpu.pkg").write_text("<Cpu/>", encoding="utf-8")
            proj = ProjectInfo(root=root, apj=root / "a.apj", family="AS4", configs=("Config1",), active_config="Config1")
            target = TargetInfo("arsim", "127.0.0.6", "arsim")

            def fake_pvit_run(*args, **kwargs):
                rt = root / "Temp" / "Simulation" / "plc-cli" / "127.0.0.6" / "runtime"
                (rt / "ar000loader.exe").write_bytes(b"exe")
                (rt / "Transfer").mkdir(parents=True, exist_ok=True)
                (rt / "Transfer" / "artransfer.br").write_bytes(b"br")
                return {"completion": "success", "log_path": "job.log", "lines": []}

            fake_proc = mock.Mock(pid=54321)
            fake_proc.poll.return_value = 42

            def fake_popen(cmd, **kwargs):
                stdout_fh = kwargs.get("stdout")
                if stdout_fh is not None and hasattr(stdout_fh, "write"):
                    stdout_fh.write(b"loader boot error: missing module\n")
                    stdout_fh.flush()
                return fake_proc

            with mock.patch.object(sim, "check_sim"), mock.patch.object(
                sim, "_read_ruc_package_info", return_value={"is_simulation": True}
            ), mock.patch.object(sim, "is_port_listening", return_value=False), mock.patch.object(
                sim.pvitransfer, "run", side_effect=fake_pvit_run
            ), mock.patch.object(
                sim.subprocess, "Popen", side_effect=fake_popen
            ), mock.patch.object(
                sim, "_kill_pid_tree"
            ):
                with self.assertRaises(PlcError) as ctx:
                    sim.sim_start(proj, "Config1", target, timeout=180.0)

            exc = ctx.exception
            self.assertEqual(exc.code, "SIM_LOADER_EXITED")
            self.assertEqual(exc.exit_code, 1)
            self.assertIn("code 42", exc.message)
            self.assertNotIn("within 180", exc.message)
            assert exc.data is not None
            self.assertEqual(exc.data["exit_code"], 42)
            self.assertIn("elapsed_s", exc.data)
            self.assertIn("ar000loader.exe", exc.data["runtime_files"])
            self.assertIn("Transfer/artransfer.br", exc.data["runtime_files"])
            self.assertIn("loader boot error: missing module", exc.data["loader_log_tail"])

    def test_sim_start_timeout_reports_elapsed_and_runtime_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ruc = root / "Binaries" / "Config1" / "PC" / "RUCPackage" / "RUCPackage.zip"
            ruc.parent.mkdir(parents=True)
            ruc.write_bytes(b"zip")
            (root / "Physical" / "Config1" / "PC").mkdir(parents=True)
            (root / "Physical" / "Config1" / "PC" / "Cpu.pkg").write_text("<Cpu/>", encoding="utf-8")
            proj = ProjectInfo(root=root, apj=root / "a.apj", family="AS6", configs=("Config1",), active_config="Config1")
            target = TargetInfo("arsim", "127.0.0.8", "arsim")

            def fake_pvit_run(*args, **kwargs):
                rt = root / "Temp" / "Simulation" / "plc-cli" / "127.0.0.8" / "runtime"
                (rt / "ar000loader.exe").write_bytes(b"exe")
                return {"completion": "success", "log_path": "job.log", "lines": []}

            fake_proc = mock.Mock(pid=65432)
            fake_proc.poll.return_value = None
            clock = iter([100.0, 281.0, 281.0])

            with mock.patch.object(sim, "check_sim"), mock.patch.object(
                sim, "_read_ruc_package_info", return_value={"is_simulation": True}
            ), mock.patch.object(sim, "is_port_listening", return_value=False), mock.patch.object(
                sim.pvitransfer, "run", side_effect=fake_pvit_run
            ), mock.patch.object(
                sim.subprocess, "Popen", return_value=fake_proc
            ), mock.patch.object(
                sim, "_kill_pid_tree"
            ), mock.patch.object(
                sim.time, "monotonic", side_effect=lambda: next(clock)
            ):
                with self.assertRaises(PlcError) as ctx:
                    sim.sim_start(proj, "Config1", target, timeout=180.0)

            exc = ctx.exception
            self.assertEqual(exc.code, "SIM_START_TIMEOUT")
            self.assertEqual(exc.exit_code, 5)
            self.assertIn("within 180.0s", exc.message)
            self.assertIn("elapsed 181.0s", exc.message)
            assert exc.data is not None
            self.assertNotIn("exit_code", exc.data)
            self.assertEqual(exc.data["elapsed_s"], 181.0)
            self.assertIn("ar000loader.exe", exc.data["runtime_files"])


if __name__ == "__main__":
    unittest.main()
