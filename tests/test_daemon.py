"""Unit tests for Stage 9 named-pipe daemon server and client (with fake host)."""

from __future__ import annotations

import json
import subprocess
import tempfile
import threading
import time
import unittest
import uuid
from multiprocessing.connection import AuthenticationError, Client, Listener
from pathlib import Path
from typing import Any, Callable
from unittest import mock

from br_plc_toolchain import build as build_mod
from br_plc_toolchain import daemon as daemon_mod
from br_plc_toolchain import pvitransfer as pvitransfer_mod
from br_plc_toolchain import sim as sim_mod
from br_plc_toolchain.daemon import (
    CREATE_BREAKAWAY_FROM_JOB,
    CREATE_NEW_PROCESS_GROUP,
    CREATE_NO_WINDOW,
    DaemonServer,
    _connect_and_send,
    _daemon_python_executable,
    _read_state,
    _spawn_daemon,
    compute_fingerprint,
)


class _FakeHost:
    def __init__(self, family: int) -> None:
        self.family = family
        self.closed = False
        self.watch_cancelled = threading.Event()

    def start(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True

    def connected_targets(self) -> list[str]:
        return ["127.0.0.2:11169"]

    def active_subscriptions(self) -> int:
        return 0

    def dispatch(self, op: str, target: dict[str, Any] | None, args: dict[str, Any], timeout: float = 60.0) -> Any:
        return {"echo_op": op, "target": target, "args": args}

    def watch(
        self,
        target: dict[str, Any],
        args: dict[str, Any],
        emit: Callable[[list[dict[str, Any]]], None],
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        for i in range(50):
            if cancel_event and cancel_event.is_set():
                self.watch_cancelled.set()
                break
            emit([{"event": "sample", "t": round(i * 0.05, 3), "var": "x", "value": i}])
            time.sleep(0.05)
        return {"samples": 50, "duration_s": 0.1, "per_var_counts": {"x": 50}}


class TestDaemon(unittest.TestCase):
    def _start_server(self, tmpdir: Path, *, idle_timeout: float = 30.0, fp: str = "fp1"):
        addr = rf"\\.\pipe\br-plc-test-{uuid.uuid4().hex[:8]}"
        sp = tmpdir / "daemon.json"
        hosts: list[_FakeHost] = []

        def _factory(fam: int) -> _FakeHost:
            h = _FakeHost(fam)
            hosts.append(h)
            return h

        srv = DaemonServer(
            6,
            host_factory=_factory,
            address=addr,
            state_path=sp,
            idle_timeout=idle_timeout,
            exit_process=False,
            fingerprint=fp,
        )
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        deadline = time.monotonic() + 5.0
        while not sp.is_file() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(sp.is_file())
        return srv, t, sp, hosts[0]

    def test_request_response_and_auth_reject(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            srv, t, sp, _ = self._start_server(Path(td))
            try:
                st = _read_state(sp)
                assert st is not None
                res = _connect_and_send(st, {"op": "read", "target": {"ip": "127.0.0.2"}, "args": {"vars": ["x"]}})
                self.assertTrue(res["ok"])
                self.assertEqual(res["data"]["echo_op"], "read")

                # Authkey rejection
                with self.assertRaises((AuthenticationError, OSError, EOFError)):
                    Client(st["address"], family="AF_PIPE", authkey=b"wrong-key-0000000000000000000000")
            finally:
                srv.stop()
                t.join(timeout=3.0)
                self.assertFalse(t.is_alive())
                self.assertIsNone(srv._listener)

    def test_stop_after_serve_loop_exited_does_not_deadlock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            srv, t, sp, _ = self._start_server(Path(td))
            st = _read_state(sp)
            assert st is not None
            with self.assertRaises((AuthenticationError, OSError, EOFError)):
                Client(st["address"], family="AF_PIPE", authkey=b"wrong-key-0000000000000000000000")
            # Simulate serve_forever() observing _stop_ev and exiting before stop() connects.
            srv._stop_ev.set()
            try:
                c = Client(st["address"], family="AF_PIPE")
                c.close()
            except OSError:
                pass
            t.join(timeout=3.0)
            self.assertFalse(t.is_alive())
            self.assertIsNone(srv._listener)

            done = threading.Event()

            def _call_stop() -> None:
                srv.stop()
                done.set()

            stopper = threading.Thread(target=_call_stop, daemon=True)
            stopper.start()
            self.assertTrue(done.wait(timeout=2.0))

            # Also guard the narrower race where _listener is still open after loop exit.
            orphan_addr = rf"\\.\pipe\br-plc-orphan-{uuid.uuid4().hex[:8]}"
            orphan_srv = DaemonServer(
                6,
                host_factory=_FakeHost,
                address=orphan_addr,
                state_path=Path(td) / "orphan.json",
                exit_process=False,
                fingerprint="fp1",
            )
            orphan_listener = Listener(orphan_addr, family="AF_PIPE", authkey=orphan_srv.authkey)
            try:
                orphan_done = threading.Event()
                threading.Thread(target=lambda: (orphan_srv.stop(), orphan_done.set()), daemon=True).start()
                self.assertTrue(orphan_done.wait(timeout=2.0))
            finally:
                orphan_listener.close()

    def test_eof_during_handshake_keeps_server_alive(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            srv, t, sp, _ = self._start_server(Path(td))
            try:
                st = _read_state(sp)
                assert st is not None
                raw = Client(st["address"], family="AF_PIPE")
                raw.close()
                res = _connect_and_send(st, {"op": "read", "target": {"ip": "127.0.0.2"}, "args": {"vars": ["x"]}})
                self.assertTrue(res["ok"])
                self.assertEqual(res["data"]["echo_op"], "read")
            finally:
                srv.stop()
                t.join(timeout=3.0)
                self.assertFalse(t.is_alive())

    def test_watch_client_disconnect_stops_server(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            srv, t, sp, host = self._start_server(Path(td))
            try:
                st = _read_state(sp)
                assert st is not None
                conn = Client(st["address"], family="AF_PIPE", authkey=bytes.fromhex(st["authkey"]))
                conn.send_bytes(json.dumps({"op": "watch", "target": {"ip": "127.0.0.2"}, "args": {}}).encode())
                first = json.loads(conn.recv_bytes().decode())
                self.assertEqual(first["events"][0]["event"], "sample")
                conn.close()
                self.assertTrue(host.watch_cancelled.wait(timeout=3.0))
            finally:
                srv.stop()
                t.join(timeout=3.0)
                self.assertFalse(t.is_alive())
                self.assertIsNone(srv._listener)

    def test_fingerprint_changes_on_mtime(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            f = root / "a.py"
            f.write_text("x = 1\n", encoding="utf-8")
            fp1 = compute_fingerprint(root)
            f.write_text("x = 22\n", encoding="utf-8")
            fp2 = compute_fingerprint(root)
            self.assertNotEqual(fp1, fp2)

    def test_idle_timeout_exits(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            _, t, sp, host = self._start_server(Path(td), idle_timeout=1.5)
            t.join(timeout=5.0)
            self.assertFalse(t.is_alive())
            self.assertTrue(host.closed)
            self.assertFalse(sp.exists())

    def test_daemon_python_executable_prefers_pythonw(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            py = root / "python.exe"
            pyw = root / "pythonw.exe"
            py.write_bytes(b"")
            with mock.patch.object(daemon_mod.sys, "executable", str(py)):
                self.assertEqual(_daemon_python_executable(), str(py))
                pyw.write_bytes(b"")
                self.assertEqual(_daemon_python_executable(), str(pyw))

    def test_spawn_daemon_flags_and_startupinfo_no_detached_conflict(self) -> None:
        detached_process = 0x00000008
        calls: list[dict[str, Any]] = []

        def _fake_popen(cmd: list[str], **kwargs: Any) -> mock.MagicMock:
            calls.append({"cmd": cmd, "kwargs": kwargs})
            if len(calls) == 1:
                raise OSError("breakaway denied")
            return mock.MagicMock()

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            py = root / "python.exe"
            pyw = root / "pythonw.exe"
            py.write_bytes(b"")
            pyw.write_bytes(b"")
            with (
                mock.patch.object(daemon_mod, "daemon_state_dir", return_value=root),
                mock.patch.object(daemon_mod.sys, "executable", str(py)),
                mock.patch.object(daemon_mod.subprocess, "Popen", side_effect=_fake_popen),
            ):
                _spawn_daemon(6)

        self.assertEqual(len(calls), 2)
        first_cmd = calls[0]["cmd"]
        self.assertEqual(first_cmd[0], str(pyw))
        self.assertEqual(first_cmd[1:], ["-m", "br_plc_toolchain", "__daemon__", "pvi6"])

        first_flags = calls[0]["kwargs"]["creationflags"]
        self.assertEqual(first_flags, CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB)
        self.assertEqual(first_flags & detached_process, 0)

        fallback_flags = calls[1]["kwargs"]["creationflags"]
        self.assertEqual(fallback_flags, CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP)
        self.assertEqual(fallback_flags & detached_process, 0)

        for call in calls:
            si = call["kwargs"]["startupinfo"]
            if hasattr(subprocess, "STARTUPINFO"):
                self.assertIsNotNone(si)
                self.assertTrue(si.dwFlags & subprocess.STARTF_USESHOWWINDOW)
                self.assertEqual(si.wShowWindow, subprocess.SW_HIDE)

    def test_taskkill_helpers_use_create_no_window(self) -> None:
        expected_flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        with mock.patch.object(daemon_mod.subprocess, "run") as m_run:
            daemon_mod._kill_pid(1234)
            m_run.assert_called_once()
            self.assertEqual(m_run.call_args.kwargs["creationflags"], expected_flag)

        with mock.patch.object(build_mod.subprocess, "run") as m_run:
            build_mod._kill_tree(2345)
            m_run.assert_called_once()
            self.assertEqual(m_run.call_args.kwargs["creationflags"], expected_flag)

        fake_proc = mock.MagicMock()
        fake_proc.pid = 3456
        with mock.patch.object(pvitransfer_mod.subprocess, "run") as m_run:
            pvitransfer_mod._kill_tree(fake_proc)
            m_run.assert_called_once()
            self.assertEqual(m_run.call_args.kwargs["creationflags"], expected_flag)

        with mock.patch.object(sim_mod.subprocess, "run") as m_run:
            sim_mod._kill_pid_tree(4567)
            m_run.assert_called_once()
            self.assertEqual(m_run.call_args.kwargs["creationflags"], expected_flag)


if __name__ == "__main__":
    unittest.main()
