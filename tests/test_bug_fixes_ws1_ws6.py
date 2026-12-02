from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
MCP_ROOT = REPO_ROOT / "tools" / "mcp_server"
TOOLS_ROOT = REPO_ROOT / "tools"
for entry in (str(SRC_ROOT), str(MCP_ROOT), str(TOOLS_ROOT)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import arsim_provision  # noqa: E402
import as_library_manager  # noqa: E402
import audit  # noqa: E402
import locks  # noqa: E402
import server  # noqa: E402
import toolchain  # noqa: E402
from br_plc_toolchain.cli import (  # noqa: E402
    EXIT_CONFLICT,
    EXIT_TIMEOUT,
    EXIT_VALIDATION,
    exit_code_for_payload,
    install_skill,
    run_cli,
)
from br_plc_toolchain.daemon.client import DaemonClient, DaemonError  # noqa: E402


class BugFixWorkstreamsTests(unittest.TestCase):
    # --- WS-1: Occupancy ExecutionPolicy Bypass, CalledProcessError diagnostics, AS6 summary ---

    def test_occupancy_passes_execution_policy_bypass_and_reports_policy_block(self) -> None:
        captured: dict[str, object] = {}

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["check"] = kwargs.get("check")
            return SimpleNamespace(
                returncode=1,
                stdout="",
                stderr="File arsim_occupancy.ps1 cannot be loaded because running scripts is disabled on this system. Execution_Policies",
            )

        with mock.patch.object(toolchain.subprocess, "run", side_effect=fake_run):
            with self.assertRaises(toolchain.ToolchainError) as ctx:
                toolchain.plc_check_arsim_occupancy({"addresses": ["127.0.0.1"]})

        self.assertIn("-ExecutionPolicy", captured["cmd"])
        self.assertIn("Bypass", captured["cmd"])
        self.assertFalse(captured["check"])
        self.assertEqual(ctx.exception.error_code, "POWERSHELL_EXECUTION_POLICY_BLOCKED")
        self.assertIn("running scripts is disabled", ctx.exception.details["stderr"])

    def test_server_classifies_called_process_error_with_policy_detection(self) -> None:
        exc = subprocess.CalledProcessError(
            1,
            ["powershell.exe"],
            output="",
            stderr="PSSecurityException UnauthorizedAccess Execution_Policies",
        )
        code, retryable, stage, remediation = server.classify_exception(exc)
        self.assertEqual(code, "POWERSHELL_EXECUTION_POLICY_BLOCKED")
        self.assertFalse(retryable)
        self.assertEqual(stage, "execution")
        self.assertTrue(remediation)

        generic = subprocess.CalledProcessError(2, ["cmd"], output="out", stderr="boom")
        code2, _, _, _ = server.classify_exception(generic)
        self.assertEqual(code2, "SUBPROCESS_FAILED")

    def test_build_summary_includes_security_risks_for_as6(self) -> None:
        as6 = toolchain.summarize(
            "Build",
            {"parsed_errors": 0, "parsed_security_risks": 4, "parsed_warnings": 0},
        )
        self.assertEqual(as6, "0 error(s), 4 security risk(s), 0 warning(s)")

        as4 = toolchain.summarize(
            "Build",
            {"parsed_errors": 0, "parsed_warnings": 2},
        )
        self.assertEqual(as4, "0 error(s), 2 warning(s)")

    # --- WS-2: Zombie lock PID reclamation, active_requests protection, fast-fail on daemon death ---

    def test_zombie_lock_held_by_dead_pid_is_reclaimed_immediately(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lock_dir = Path(tmp)
            # Spawn a short-lived process and wait for it to exit to guarantee a dead PID
            child = subprocess.Popen([sys.executable, "-c", "pass"])
            dead_pid = child.pid
            child.wait(timeout=10)

            key = "project:demo:Config1"
            path = locks.lock_path(key, lock_dir)
            path.write_text(
                json.dumps(
                    {
                        "key": key,
                        "token": "dead-token",
                        "pid": dead_pid,
                        "created_epoch": time.time(),
                        "metadata": {"tool": "plc_build_project"},
                    }
                ),
                encoding="utf-8",
            )

            acquired = locks.acquire_lock(key, directory=lock_dir, stale_after_seconds=7200)
            self.addCleanup(acquired.release)
            self.assertNotEqual(acquired.token, "dead-token")
            reclaim_log = lock_dir / "lock_reclaim.log"
            self.assertTrue(reclaim_log.is_file())
            self.assertIn("dead_owner_pid", reclaim_log.read_text(encoding="utf-8"))

    def test_daemon_defers_restart_when_active_requests_nonzero(self) -> None:
        self.assertTrue(DaemonClient._daemon_is_busy({"active_requests": 1, "active_downloads": 0, "active_traces": 0}))
        self.assertTrue(DaemonClient._daemon_is_busy({"active_requests": 0, "active_downloads": 1, "active_traces": 0}))
        self.assertTrue(DaemonClient._daemon_is_busy({"active_requests": 0, "active_downloads": 0, "active_traces": 1}))
        self.assertFalse(DaemonClient._daemon_is_busy({"active_requests": 0, "active_downloads": 0, "active_traces": 0}))

    def test_http_json_fails_fast_when_watched_daemon_pid_exits(self) -> None:
        # Start a slow local HTTP server that sleeps for 30s on POST /v1/invoke
        class SlowHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                time.sleep(10.0)
                try:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'{"ok": true}')
                except OSError:
                    pass

            def log_message(self, format, *args):
                return

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), SlowHandler)
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)

        # Spawn a dummy process representing the daemon PID and kill it after 0.5s
        dummy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(lambda: dummy.kill() if dummy.poll() is None else None)

        def kill_soon():
            time.sleep(0.5)
            dummy.kill()
            dummy.wait(timeout=5)

        killer = threading.Thread(target=kill_soon, daemon=True)
        killer.start()

        with tempfile.TemporaryDirectory() as tmp:
            client = DaemonClient(state_dir=Path(tmp))
            state = {"host": "127.0.0.1", "port": port, "token": "tok", "pid": dummy.pid}
            started = time.monotonic()
            with self.assertRaises(DaemonError) as ctx:
                client._http_json(state, "POST", "/v1/invoke", body={"tool": "x"}, timeout=30.0, watch_pid=dummy.pid)
            elapsed = time.monotonic() - started

        self.assertEqual(ctx.exception.error_code, "DAEMON_UNAVAILABLE")
        self.assertLess(elapsed, 4.0, f"Expected fast fail on daemon exit, took {elapsed:.2f}s")

    # --- WS-3: Provision timeout budget + diagnostics, run_state & ensure_run ---

    def test_provision_honors_timeout_and_emits_stage_timings_and_tails_on_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "demo.apj"
            project.touch()
            package = root / "ruc.zip"
            package.touch()
            options = {
                "project_path": str(project),
                "project_config_path": str(root / "br-auto-dev.json"),
                "config": "Config1",
                "target": "arsim",
            }
            chain = SimpleNamespace(family="AS6", pvi_transfer_exe=root / "transfer.exe")

            def fake_popen(args, **kwargs):
                if str(args[0]).endswith("transfer.exe"):
                    run_dir = Path(kwargs["cwd"])
                    runtime = run_dir / "runtime"
                    runtime.mkdir(parents=True, exist_ok=True)
                    (runtime / "ar000loader.exe").touch()
                    (runtime / "AR000log.txt").write_text("boot line 1\nboot line 2\n", encoding="utf-8")
                    (run_dir / "install.log").write_text("step 1\nPROCESS FINISHED (SUCCESS)\n", encoding="utf-8")
                    return SimpleNamespace(pid=101, wait=lambda timeout: 0)
                return SimpleNamespace(pid=102, poll=lambda: None)

            def free_occupancy(_args):
                return {"ok": True, "slots": [{"state": "free", "conflicts": []}]}

            with mock.patch.object(arsim_provision.subprocess, "Popen", side_effect=fake_popen), \
                 mock.patch.object(toolchain, "terminate_process_tree", return_value={"succeeded": True}):
                result = arsim_provision.provision(
                    options,
                    {"ip": "127.0.0.4"},
                    {"package_path": str(package)},
                    chain,
                    free_occupancy,
                    timeout=2,
                    registry_path=root / "instances.json",
                )

            self.assertFalse(result["ok"])
            self.assertEqual(result["error_code"], "ARSIM_START_TIMEOUT")
            self.assertIn("stage_timings", result)
            self.assertIn("startup_s", result["stage_timings"])
            self.assertIn("PROCESS FINISHED (SUCCESS)", "\n".join(result["install_log_tail"]))
            self.assertIn("boot line 2", "\n".join(result["arsim_log_tail"]))
            self.assertIsNotNone(result["last_occupancy"])

    def test_normalize_run_state_and_start_arsim_auto_warmstart(self) -> None:
        self.assertEqual(toolchain._normalize_run_state("RunState=RUN (1)"), "RUN")
        self.assertEqual(toolchain._normalize_run_state("SERVICE"), "SERV")
        self.assertEqual(toolchain._normalize_run_state("SERV"), "SERV")
        self.assertEqual(toolchain._normalize_run_state("DIAG"), "DIAG")

        def fake_run_plc(command, **kwargs):
            if command == "StartArsim":
                return {"command": "StartArsim", "ok": True, "ip": "127.0.0.1", "process_id": 555}
            if command == "Probe":
                return {"command": "Probe", "ok": True, "plc_status": "SERVICE", "cpu_type": "AR000", "ar_version": "6.0"}
            raise AssertionError(f"Unexpected command {command}")

        fake_ws = {
            "restart": {"ok": True, "mode": "warmstart"},
            "cpu_status": "RUN",
            "run_state": "RUN",
        }
        fake_options = {
            "target": "arsim",
            "project_path": "demo.apj",
            "config": "Config1",
            "targets_path": "br-auto-dev.json",
            "toolchain": "as6_default",
            "toolchains_path": "config/toolchains/toolchains.json",
        }

        with mock.patch.object(toolchain, "resolve_call_options", return_value=fake_options), \
             mock.patch.object(toolchain, "run_plc_toolchain", side_effect=fake_run_plc), \
             mock.patch.object(toolchain, "_warmstart_arsim_to_run", return_value=fake_ws) as ws_mock:
            res = toolchain.plc_start_arsim({"target": "arsim", "execute": True, "readiness": "run"})

        self.assertTrue(res["ok"])
        ws_mock.assert_called_once()
        self.assertTrue(res["data"]["auto_warmstarted"])
        self.assertEqual(res["data"]["run_state"], "RUN")
        self.assertEqual(res["data"]["deployment_state"], "runtime_running")

    # --- WS-4: Audit query, log tail, and project log mirror ---

    def test_audit_mirror_show_list_and_logs_tail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj_dir = root / "ext_proj"
            proj_dir.mkdir()
            apj = proj_dir / "ext.apj"
            apj.write_text("<Project />", encoding="utf-8")
            (proj_dir / "br-auto-dev.json").write_text(
                json.dumps({"mirror_logs": True, "targets": {"arsim": {"role": "arsim", "ip": "127.0.0.1"}}}),
                encoding="utf-8",
            )
            audit_dir = root / "var" / "audit"
            op_id = "op_test_ws4_123456"
            written = audit.write_audit_event(
                tool="plc_build_project",
                status="succeeded",
                arguments={"project_path": str(apj), "target": "arsim"},
                operation_id=op_id,
                lock_keys=["project:ext:Config1"],
                result={"ok": True, "data": {"parsed_security_risks": 4, "build_command": ["BR.AS.Build.exe"]}},
                directory=audit_dir,
            )
            self.assertTrue(Path(written).is_file())
            mirrored = list((proj_dir / ".br-auto-dev" / "logs" / "audit").glob("*/*.json"))
            self.assertEqual(len(mirrored), 1)

            found = audit.find_audit_events(op_id, directory=audit_dir)
            self.assertTrue(found["ok"])
            self.assertEqual(found["count"], 1)
            self.assertEqual(found["events"][0]["event"]["result_summary"]["parsed_security_risks"], 4)

            listed = audit.list_audit_events(limit=5, directory=audit_dir)
            self.assertTrue(listed["ok"])
            self.assertEqual(listed["count"], 1)

            log_dir = root / "var" / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            (log_dir / "build_ext_12345678_Config1_abc.log").write_text("line1\nline2\nline3\n", encoding="utf-8")
            tailed = audit.tail_logs(kind="build", lines=2, repo_root=root)
            self.assertTrue(tailed["ok"])
            self.assertEqual(tailed["sources"][0]["lines"], ["line2", "line3"])

            with self.assertRaises(ValueError):
                audit.tail_logs(file_name="..\\..\\secret.txt", repo_root=root)

    # --- WS-5: External project library manager, variable shorthand, exit codes, wrapper fallback ---

    def test_external_project_library_plan_add_and_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_repo = root / "toolchain_repo"
            fake_repo.mkdir()
            ext_proj = root / "external_business_project"
            lib_dir = ext_proj / "Logical" / "Libraries"
            lib_dir.mkdir(parents=True)
            apj = ext_proj / "demo.apj"
            apj.write_text("<Project />", encoding="utf-8")
            (lib_dir / "Package.pkg").write_text(
                '<?xml version="1.0" encoding="utf-8"?>\n'
                '<Package SubType="LibrariesPackage" PackageType="LibrariesPackage" '
                'xmlns="http://br-automation.co.at/AS/Package">\n'
                '  <Objects>\n'
                '  </Objects>\n'
                '</Package>\n',
                encoding="utf-8",
            )
            source_lib_root = root / "as_install_libs"
            src_lib = source_lib_root / "DemoLib" / "V1.00.0"
            src_lib.mkdir(parents=True)
            (src_lib / "Binary.lby").write_text(
                '<Library Version="1.00.0" xmlns="http://br-automation.co.at/AS/Library"><Files><File>DemoLib.fun</File></Files></Library>',
                encoding="utf-8",
            )
            (src_lib / "DemoLib.fun").write_text("FUNCTION DemoFn : BOOL\nEND_FUNCTION\n", encoding="utf-8")

            targets_file = ext_proj / "br-auto-dev.json"
            targets_file.write_text(json.dumps({"targets": {"arsim": {"role": "arsim", "ip": "127.0.0.1"}}}), encoding="utf-8")

            plan = as_library_manager.plan_library_add(
                fake_repo,
                apj,
                targets_file,
                "DemoLib",
                None,
                [source_lib_root],
            )
            self.assertTrue(plan["ok"], plan)
            self.assertEqual([item["name"] for item in plan["libraries_to_add"]], ["DemoLib"])

            added = as_library_manager.add_project_library(
                fake_repo,
                apj,
                targets_file,
                "DemoLib",
                None,
                True,
                [source_lib_root],
            )
            self.assertTrue(added["ok"], added)
            self.assertTrue((lib_dir / "DemoLib" / "Binary.lby").is_file())

            rolled = as_library_manager.rollback_transaction(
                fake_repo,
                added["transaction_id"],
            )
            self.assertTrue(rolled["ok"], rolled)
            self.assertFalse((lib_dir / "DemoLib").exists())

    def test_variable_shorthand_and_exit_codes(self) -> None:
        # Global variable without --scope should NOT fail validation
        from br_plc_toolchain.cli.app import _apply_variable_ref_args, _CliUsageError

        args: dict[str, object] = {}
        _apply_variable_ref_args(args, SimpleNamespace(name="gDataSQLHeartBeat", scope=None, task=None))
        self.assertEqual(args, {"scope": "global", "name": "gDataSQLHeartBeat"})

        args2: dict[str, object] = {}
        _apply_variable_ref_args(args2, SimpleNamespace(name="Main:bReady", scope=None, task=None))
        self.assertEqual(args2, {"scope": "task", "task": "Main", "name": "bReady"})

        with self.assertRaises(_CliUsageError) as ctx:
            _apply_variable_ref_args({}, SimpleNamespace(name="bReady", scope="task", task=None))
        self.assertTrue(ctx.exception.remediation)

        self.assertEqual(exit_code_for_payload({"ok": False, "error_code": "ARSIM_START_TIMEOUT"}), EXIT_TIMEOUT)
        self.assertEqual(exit_code_for_payload({"ok": False, "error_code": "INSTALL_TIMEOUT"}), EXIT_TIMEOUT)
        self.assertEqual(exit_code_for_payload({"ok": False, "error_code": "ARSIM_IP_OCCUPIED"}), EXIT_CONFLICT)

    def test_skill_wrapper_falls_back_to_path_and_propagates_exit_code_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "downstream_proj"
            project_dir.mkdir()
            res = install_skill(project_dir, targets=["agents"], force=True)
            self.assertTrue(res["ok"])
            wrapper = project_dir / ".agents" / "skills" / "br-plc-toolchain" / "scripts" / "plc-cli.cmd"

            # Corrupt DEFAULT_ROOT inside wrapper so it MUST fall back to PATH
            content = wrapper.read_text(encoding="utf-8")
            broken = content.replace(str(REPO_ROOT.resolve()), r"C:\nonexistent_toolchain_dir_12345")
            wrapper.write_text(broken, encoding="utf-8")

            env = dict(os.environ)
            env.pop("BR_PLC_TOOLCHAIN_ROOT", None)
            env["PATH"] = f"{REPO_ROOT.resolve()};{env.get('PATH', '')}"

            ok_run = subprocess.run(
                ["cmd.exe", "/c", str(wrapper), "--version"],
                capture_output=True,
                text=True,
                env=env,
                timeout=30,
                check=False,
            )
            self.assertEqual(ok_run.returncode, 0, ok_run.stderr)
            self.assertIn("br-plc-toolchain", ok_run.stdout)

            # Verify exit code 2 propagation through wrapper on CLI_USAGE_ERROR
            bad_run = subprocess.run(
                ["cmd.exe", "/c", str(wrapper), "runtime", "read", "--json"],
                capture_output=True,
                text=True,
                env=env,
                timeout=30,
                check=False,
            )
            self.assertEqual(bad_run.returncode, EXIT_VALIDATION, bad_run.stdout + bad_run.stderr)


if __name__ == "__main__":
    unittest.main()
