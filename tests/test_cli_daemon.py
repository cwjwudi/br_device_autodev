from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch


REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
MCP_ROOT = REPO_ROOT / "tools" / "mcp_server"
for p in (str(SRC_ROOT), str(MCP_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from br_plc_toolchain.backends.pvi import PviSessionManager  # noqa: E402
from br_plc_toolchain.backends.pvi.models import PviTarget, VariableRef  # noqa: E402
from br_plc_toolchain.cli import EXIT_OK, EXIT_POLICY, run_cli  # noqa: E402
from br_plc_toolchain.daemon import DaemonClient, DaemonSessionPool  # noqa: E402
from br_plc_toolchain.daemon.server import LocalDaemonServer  # noqa: E402
from br_plc_toolchain.services import RuntimePviService, TraceManager  # noqa: E402
import server as mcp_server  # noqa: E402


class _FakeTraceWorker:
    def __init__(self, target: PviTarget) -> None:
        self.target = target
        self.running = True
        self.dirty = False
        self.counter = 0

    def start(self) -> None:
        self.running = True

    def close(self) -> None:
        self.running = False

    def call(self, operation: str, **kwargs):
        if operation == "health":
            return {
                "ok": True,
                "cpu_state": "RUN",
                "cpu_type": "AR000",
                "order_number": "AR000",
                "ar_version": "V4.93",
                "generation": 1,
                "ip": self.target.ip,
            }
        if operation == "list_tasks":
            return {"ok": True, "tasks": ["Main"]}
        if operation == "variable_info":
            ref: VariableRef = kwargs["ref"]
            return {"ok": True, "name": ref.canonical, "type": "DINT", "readable": True, "writable": True}
        if operation == "read":
            ref = kwargs["ref"]
            return {"ok": True, "name": ref.canonical, "value": self.counter, "type": "DINT"}
        if operation == "read_many":
            self.counter += 1
            refs: list[VariableRef] = kwargs["refs"]
            return {
                "ok": True,
                "values": {
                    r.canonical: {"value": self.counter, "type": "DINT"}
                    for r in refs
                },
                "errors": {},
            }
        if operation == "write":
            ref = kwargs["ref"]
            val = kwargs["value"]
            return {"ok": True, "name": ref.canonical, "value": val, "readback": val}
        raise AssertionError(f"Unexpected op: {operation}")


def _make_project_config(root: Path, name: str, ip: str, blacklisted_var: str) -> Path:
    proj = root / name
    proj.mkdir(parents=True, exist_ok=True)
    (proj / f"{name}.apj").write_text("<Project />", encoding="utf-8")
    cfg = {
        "schema_version": 1,
        "project_path": f"{name}.apj",
        "config": "Config1",
        "toolchain": "as4_default",
        "target": "arsim",
        "targets": {
            "arsim": {
                "ip": ip,
                "role": "arsim",
                "allow_auto_download": True,
            }
        },
        "pvi": {
            "enabled": True,
            "write_policy": "blacklist",
            "write_blacklist": [blacklisted_var],
        },
    }
    (proj / "br-auto-dev.json").write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    return proj


class CliDaemonTests(unittest.TestCase):
    def test_inprocess_daemon_auth_scope_isolation_and_persistent_trace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            state_dir = tmp_path / "daemon"
            trace_dir = tmp_path / "traces"
            audit_dir = tmp_path / "audit"
            lock_dir = tmp_path / "locks"

            proj_a = _make_project_config(tmp_path, "ProjA", "127.0.0.11", "Main:bOnlyBlockedInA")
            proj_b = _make_project_config(tmp_path, "ProjB", "127.0.0.12", "Main:bOnlyBlockedInB")

            created_services: list[RuntimePviService] = []

            def _service_factory() -> RuntimePviService:
                svc = RuntimePviService(
                    manager=PviSessionManager(worker_factory=_FakeTraceWorker),
                    discovery_root=tmp_path / "discovery",
                )
                created_services.append(svc)
                return svc

            pool = DaemonSessionPool(
                service_factory=_service_factory,
                trace_factory=lambda svc: TraceManager(svc, root=trace_dir),
            )
            daemon = LocalDaemonServer(
                state_dir=state_dir,
                idle_timeout_seconds=60.0,
                session_pool=pool,
            )
            daemon.start()
            serve_thread = threading.Thread(target=daemon.serve_forever, daemon=True)
            serve_thread.start()
            try:
                self.assertEqual(daemon.host, "127.0.0.1")
                self.assertGreater(daemon.port, 0)

                # 1. Unauthorized requests are rejected with HTTP 401
                url = f"http://{daemon.host}:{daemon.port}/v1/status"
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(url, timeout=2.0)
                self.assertEqual(ctx.exception.code, 401)

                bad_req = urllib.request.Request(url, headers={"Authorization": "Bearer wrong-token"})
                with self.assertRaises(urllib.error.HTTPError) as ctx2:
                    urllib.request.urlopen(bad_req, timeout=2.0)
                self.assertEqual(ctx2.exception.code, 401)

                with (
                    patch.object(mcp_server, "AUDIT_DIR", audit_dir),
                    patch.object(mcp_server, "LOCK_DIR", lock_dir),
                ):
                    # 2. Scope isolation: ProjA and ProjB both use target="arsim" with distinct policies/IPs
                    code_a, res_a, _ = run_cli([
                        "runtime", "write",
                        "-p", str(proj_a), "-t", "arsim",
                        "--name", "Main:bOnlyBlockedInA", "--value", "1", "--execute",
                        "--daemon-dir", str(state_dir), "--json",
                    ])
                    self.assertEqual(code_a, EXIT_POLICY, res_a)

                    code_b, res_b, _ = run_cli([
                        "runtime", "write",
                        "-p", str(proj_b), "-t", "arsim",
                        "--name", "Main:bOnlyBlockedInA", "--value", "1", "--execute",
                        "--daemon-dir", str(state_dir), "--json",
                    ])
                    self.assertEqual(code_b, EXIT_OK, res_b)
                    self.assertEqual(len(created_services), 2)

                    # Re-invoking ProjB reuses existing service (still 2 services total)
                    code_b2, res_b2, _ = run_cli([
                        "runtime", "read",
                        "-p", str(proj_b), "-t", "arsim",
                        "--name", "Main:nCount",
                        "--daemon-dir", str(state_dir), "--json",
                    ])
                    self.assertEqual(code_b2, EXIT_OK, res_b2)
                    self.assertEqual(len(created_services), 2)

                    # 3. Cross-command persistent Trace lifecycle (start -> status -> read -> stop)
                    code_s, started, _ = run_cli([
                        "trace", "start",
                        "-p", str(proj_a), "-t", "arsim",
                        "Main:nCount", "--duration", "10", "--interval-ms", "20",
                        "--daemon-dir", str(state_dir), "--json",
                    ])
                    self.assertEqual(code_s, EXIT_OK, started)
                    trace_id = started["trace_id"]
                    self.assertTrue(trace_id.startswith("trace-"))

                    time.sleep(0.15)

                    # Query status WITHOUT passing -p or -t: daemon locates owning scope by trace_id!
                    code_st, st_payload, _ = run_cli([
                        "trace", "status", "--trace-id", trace_id,
                        "--daemon-dir", str(state_dir), "--json",
                    ])
                    self.assertEqual(code_st, EXIT_OK, st_payload)
                    self.assertEqual(st_payload["trace_id"], trace_id)

                    code_stop, stop_payload, _ = run_cli([
                        "trace", "stop", "--trace-id", trace_id,
                        "--daemon-dir", str(state_dir), "--json",
                    ])
                    self.assertEqual(code_stop, EXIT_OK, stop_payload)
                    self.assertEqual(stop_payload["state"], "stopped")

                    code_rd, rd_payload, _ = run_cli([
                        "trace", "read", "--trace-id", trace_id,
                        "--daemon-dir", str(state_dir), "--json",
                    ])
                    self.assertEqual(code_rd, EXIT_OK, rd_payload)
                    self.assertGreaterEqual(rd_payload["sample_count"], 1)
            finally:
                daemon.request_shutdown()
                serve_thread.join(timeout=5.0)
                daemon.close()

    def test_lazy_spawn_concurrent_lock_status_restart_stop_and_no_daemon(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "daemon_state"

            # --no-daemon must NOT spawn a daemon
            code, payload, _ = run_cli([
                "report", "list", "--limit", "2",
                "--no-daemon", "--daemon-dir", str(state_dir), "--json",
            ])
            self.assertEqual(code, EXIT_OK, payload)
            self.assertFalse((state_dir / "daemon.json").exists())

            # Concurrent ensure_running calls must spawn only ONE daemon PID
            client = DaemonClient(state_dir=state_dir, idle_timeout_seconds=60.0)
            try:
                with ThreadPoolExecutor(max_workers=4) as pool:
                    futures = [pool.submit(client.ensure_running) for _ in range(4)]
                    states = [f.result()[0] for f in futures]
                pids = {int(s["pid"]) for s in states}
                self.assertEqual(len(pids), 1, f"Expected single daemon PID, got {pids}")
                first_pid = next(iter(pids))

                # daemon status
                code, st, _ = run_cli(["daemon", "status", "--daemon-dir", str(state_dir), "--json"])
                self.assertEqual(code, EXIT_OK, st)
                self.assertTrue(st["running"])
                self.assertEqual(st["pid"], first_pid)
                self.assertEqual(st["host"], "127.0.0.1")

                # CLI invocation uses running daemon
                code, res, _ = run_cli(["report", "list", "--limit", "2", "--daemon-dir", str(state_dir), "--json"])
                self.assertEqual(code, EXIT_OK, res)
                self.assertEqual(res["execution_mode"], "daemon")

                # daemon restart spawns a new PID
                code, rst, _ = run_cli(["daemon", "restart", "--daemon-dir", str(state_dir), "--json"])
                self.assertEqual(code, EXIT_OK, rst)
                self.assertTrue(rst["running"])
                self.assertNotEqual(rst["pid"], first_pid)
                second_pid = rst["pid"]

                # Code fingerprint change triggers automatic restart on next invoke
                with patch.dict(os.environ, {"BR_PLC_DAEMON_CODE_FINGERPRINT": "changed-fp-test"}):
                    code, res2, _ = run_cli(["report", "list", "--limit", "1", "--daemon-dir", str(state_dir), "--json"])
                    self.assertEqual(code, EXIT_OK, res2)
                    st2 = client.status()
                    self.assertTrue(st2["running"])
                    self.assertNotEqual(st2["pid"], second_pid)
                    self.assertEqual(st2["code_fingerprint"], "changed-fp-test")

                # daemon stop terminates cleanly
                code, stopped, _ = run_cli(["daemon", "stop", "--daemon-dir", str(state_dir), "--json"])
                self.assertEqual(code, EXIT_OK, stopped)
                self.assertTrue(stopped["stopped"])
                self.assertFalse(client.status()["running"])
            finally:
                client.stop()

    def test_idle_auto_exit(self) -> None:
        from br_plc_toolchain.daemon.client import _process_alive

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "daemon_idle"
            client = DaemonClient(state_dir=state_dir, idle_timeout_seconds=1.0)
            try:
                state, _ = client.ensure_running()
                pid = int(state["pid"])
                self.assertTrue(client.status()["running"])
                self.assertGreater(pid, 0)

                deadline = time.monotonic() + 10.0
                exited = False
                while time.monotonic() < deadline:
                    if not client.status()["running"] and not _process_alive(pid):
                        exited = True
                        break
                    time.sleep(0.2)
                self.assertTrue(exited, "Daemon did not auto-exit after idle timeout")
            finally:
                client.stop()


if __name__ == "__main__":
    unittest.main()
