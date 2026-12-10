"""Tests for subprocess-isolated PVI worker (Phase 3.1)."""

from __future__ import annotations

import os
import signal
import time
from typing import Any

import pytest

from br_plc_toolchain.backends.pvi import (
    PviSessionManager,
    PviTarget,
    SubprocessPviWorker,
    VariableRef,
)


class _SubprocessStubWorker:
    """Stub PVI worker loaded inside worker_main subprocess for tests."""

    def __init__(self, target: PviTarget) -> None:
        self.target = target
        self._running = False
        self._dirty = False
        self._values: dict[str, Any] = {"Main:Counter": 42, "gFlag": True}

    @property
    def running(self) -> bool:
        return self._running

    @property
    def dirty(self) -> bool:
        return self._dirty

    def start(self) -> None:
        self._running = True

    def close(self) -> None:
        self._running = False

    def call(self, operation: str, **arguments: Any) -> Any:
        if operation == "health":
            return {
                "ok": True,
                "pid": os.getpid(),
                "target": self.target.name,
                "pvi_family": self.target.pvi_family,
                "env_dll_path": os.environ.get("PVIPY_PVIDLLPATH"),
            }
        if operation == "read":
            ref: VariableRef = arguments["ref"]
            assert isinstance(ref, VariableRef)
            return {
                "ok": True,
                "variable": ref.canonical,
                "value": self._values.get(ref.canonical, 0),
                "pid": os.getpid(),
            }
        if operation == "read_many":
            refs: list[VariableRef] = arguments["refs"]
            return {
                "ok": True,
                "results": [
                    {
                        "ok": True,
                        "variable": ref.canonical,
                        "value": self._values.get(ref.canonical, 0),
                    }
                    for ref in refs
                ],
                "pid": os.getpid(),
            }
        if operation == "write":
            ref = arguments["ref"]
            if ref.name == "ReadOnly":
                raise PermissionError(f"Variable {ref.canonical!r} is not writable")
            self._values[ref.canonical] = arguments["value"]
            return {"ok": True, "variable": ref.canonical, "readback": arguments["value"], "verified": True}
        if operation == "write_many":
            writes = arguments["writes"]
            out = []
            for ref, value in writes:
                assert isinstance(ref, VariableRef)
                self._values[ref.canonical] = value
                out.append({"ok": True, "variable": ref.canonical, "readback": value, "verified": True})
            return {"ok": True, "results": out}
        if operation == "hang":
            time.sleep(float(arguments.get("seconds", 5.0)))
            return {"ok": True}
        if operation == "fail_value":
            raise ValueError("bad argument value")
        raise ValueError(f"Unknown op: {operation}")


_STUB_SPEC = "tests.test_pvi_subprocess_worker:_SubprocessStubWorker"


def _stub_factory(target: PviTarget) -> SubprocessPviWorker:
    return SubprocessPviWorker(target, worker_class=_STUB_SPEC)


_stub_factory.isolated_process = True  # type: ignore[attr-defined]


def test_subprocess_worker_rpc_exceptions_and_clean_close() -> None:
    target = PviTarget(
        name="arsim_test",
        ip="127.0.0.1",
        pvi_family="PVI6",
        pvi_dll_path="C:/FakePVI6/Bin",
    )
    worker = SubprocessPviWorker(target, worker_class=_STUB_SPEC)
    worker.start()
    try:
        assert worker.running is True
        assert worker.dirty is False
        assert worker.pid is not None and worker.pid != os.getpid()

        health = worker.call("health")
        assert health["ok"] is True
        assert health["pid"] == worker.pid
        assert health["pvi_family"] == "PVI6"
        assert health["env_dll_path"] == "C:/FakePVI6/Bin"

        read_res = worker.call("read", ref=VariableRef(name="Counter", task="Main"))
        assert read_res["value"] == 42

        batch_write = worker.call(
            "write_many",
            writes=[
                (VariableRef(name="Counter", task="Main"), 99),
                (VariableRef(name="gFlag", scope="global"), False),
            ],
        )
        assert batch_write["ok"] is True
        assert worker.call("read", ref=VariableRef(name="Counter", task="Main"))["value"] == 99

        with pytest.raises(PermissionError, match="not writable"):
            worker.call("write", ref=VariableRef(name="ReadOnly", task="Main"), value=1)

        with pytest.raises(ValueError, match="bad argument value"):
            worker.call("fail_value")

        assert worker.running is True
        assert worker.dirty is False
    finally:
        worker.close()

    assert worker.running is False
    assert worker.last_exit_code == 0


def test_subprocess_worker_crash_recovery_and_isolation() -> None:
    manager = PviSessionManager(worker_factory=_stub_factory)
    t_as4 = PviTarget(name="as4_sim", ip="127.0.0.2", pvi_family="PVI4", pvi_dll_path="C:/FakePVI4/Bin")
    t_as6 = PviTarget(name="as6_sim", ip="127.0.0.1", pvi_family="PVI6", pvi_dll_path="C:/FakePVI6/Bin")
    try:
        h4 = manager.call(t_as4, "health")
        h6 = manager.call(t_as6, "health")
        assert h4["pid"] != h6["pid"]
        assert h4["pid"] != os.getpid()
        assert h6["pid"] != os.getpid()
        assert h4["env_dll_path"] == "C:/FakePVI4/Bin"
        assert h6["env_dll_path"] == "C:/FakePVI6/Bin"

        state4 = manager.worker_state(t_as4)
        assert state4["active"] is True
        assert state4["isolated"] is True
        assert state4["pid"] == h4["pid"]
        assert state4["pvi_family"] == "PVI4"

        # Kill AS4 worker subprocess externally
        os.kill(h4["pid"], signal.SIGTERM)
        time.sleep(0.3)

        # AS6 worker must be completely unaffected
        h6_after = manager.call(t_as6, "health")
        assert h6_after["pid"] == h6["pid"]

        # Reconnectable call on AS4 automatically spawns a fresh subprocess with a new PID
        h4_recovered = manager.call(t_as4, "health")
        assert h4_recovered["ok"] is True
        assert h4_recovered["pid"] != h4["pid"]

        # Direct call on a dead SubprocessPviWorker reports PVI_CONNECTION_LOST
        raw_worker = manager.get(t_as4)
        dead_pid = raw_worker.pid
        assert dead_pid is not None
        os.kill(dead_pid, signal.SIGTERM)
        time.sleep(0.3)
        with pytest.raises(RuntimeError, match="PVI_CONNECTION_LOST"):
            raw_worker.call("write", ref=VariableRef(name="Counter", task="Main"), value=7)
    finally:
        manager.close_all()


def test_subprocess_worker_timeout_terminates_child() -> None:
    target = PviTarget(
        name="slow_sim",
        ip="127.0.0.3",
        request_timeout_s=0.4,
    )
    worker = SubprocessPviWorker(target, worker_class=_STUB_SPEC)
    worker.start()
    try:
        with pytest.raises(TimeoutError, match="PVI_OPERATION_TIMEOUT"):
            worker.call("hang", seconds=10.0)
        assert worker.dirty is True
        assert worker.running is False
    finally:
        worker.close()
