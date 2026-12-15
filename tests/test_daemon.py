"""Unit tests for Stage 9 named-pipe daemon server and client (with fake host)."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
import uuid
from multiprocessing.connection import AuthenticationError, Client
from pathlib import Path
from typing import Any, Callable

from br_plc_toolchain.daemon import DaemonServer, _connect_and_send, _read_state, compute_fingerprint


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
        emit: Callable[[dict[str, Any]], None],
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        for i in range(50):
            if cancel_event and cancel_event.is_set():
                self.watch_cancelled.set()
                break
            emit({"event": "sample", "t": round(i * 0.05, 3), "var": "x", "value": i})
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

    def test_watch_client_disconnect_stops_server(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            srv, t, sp, host = self._start_server(Path(td))
            try:
                st = _read_state(sp)
                assert st is not None
                conn = Client(st["address"], family="AF_PIPE", authkey=bytes.fromhex(st["authkey"]))
                conn.send_bytes(json.dumps({"op": "watch", "target": {"ip": "127.0.0.2"}, "args": {}}).encode())
                first = json.loads(conn.recv_bytes().decode())
                self.assertEqual(first["event"], "sample")
                conn.close()
                self.assertTrue(host.watch_cancelled.wait(timeout=3.0))
            finally:
                srv.stop()
                t.join(timeout=3.0)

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


if __name__ == "__main__":
    unittest.main()
