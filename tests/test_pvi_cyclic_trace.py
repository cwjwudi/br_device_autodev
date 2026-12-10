"""Unit and fault-injection tests for Phase 5.2 cyclic push Trace & 1 ms Windows timer."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from br_plc_toolchain.backends.pvi.cyclic_trace import CyclicSubscription
from br_plc_toolchain.backends.pvi.models import VariableRef
from br_plc_toolchain.services.pvi_trace import PviTraceError, TraceManager, _WindowsHighResTimer


class _FakeCyclicVariable:
    def __init__(self, parent: Any, name: str, **descriptor: Any) -> None:
        self.parent = parent
        self.name = name
        self.descriptor = descriptor
        self.valueChanged: Any = None
        self.errorChanged: Any = None
        self.killed = False
        self.raise_on_kill = False

    def push_value(self, value: Any) -> None:
        if callable(self.valueChanged):
            self.valueChanged(value)

    def push_error(self, code: int) -> None:
        if callable(self.errorChanged):
            self.errorChanged(code)

    def kill(self) -> None:
        self.killed = True
        if self.raise_on_kill:
            raise RuntimeError("simulated PviXUnlink failure")


def test_cyclic_subscription_lifecycle_and_guaranteed_unlink():
    created: list[_FakeCyclicVariable] = []

    def factory(parent: Any, name: str, **descriptor: Any) -> _FakeCyclicVariable:
        var = _FakeCyclicVariable(parent, name, **descriptor)
        created.append(var)
        return var

    refs = [
        VariableRef(name="gPos", scope="global"),
        VariableRef(name="gVel", scope="global"),
        VariableRef(name="gState", scope="task", task="Main"),
    ]
    sub = CyclicSubscription(refs=refs, interval_ms=20)
    pumped: list[float] = []
    start_res = sub.start(
        parent_resolver=lambda ref: f"parent:{ref.scope}:{ref.task}",
        variable_factory=factory,
        pump_fn=lambda s: pumped.append(s),
        link_wait_s=0.1,
    )

    assert start_res["ok"] is True
    assert start_res["active_links"] == 3
    assert pumped == [0.1]
    assert len(created) == 3
    # Verify isolated PVI object names and RF=20 + CD=ref.name
    for idx, var in enumerate(created):
        assert var.name.startswith("__tr_")
        assert var.descriptor["RF"] == 20
        assert var.descriptor["CD"] == refs[idx].name

    # Push O(1) event updates
    created[0].push_value(12.5)
    created[1].push_value(3.25)
    created[2].push_error(4808)

    snap = sub.snapshot()
    assert snap["ok"] is False
    assert snap["values"]["gPos"]["value"] == 12.5
    assert snap["values"]["gVel"]["value"] == 3.25
    assert "4808" in snap["errors"]["Main:gState"]
    assert snap["event_updates_received"] == 2

    # Fault inject a kill() failure on the first handle; all others must still unlink
    created[0].raise_on_kill = True
    close_res = sub.close()
    assert close_res["remaining_links"] == 0
    assert close_res["unlinked_count"] == 2
    assert close_res["failed_unlink_count"] == 1
    assert all(v.killed for v in created)
    # Second close is idempotent
    assert sub.close()["unlinked_count"] == 0


class _FakeCyclicService:
    def __init__(self, *, fail_on_snapshot_call: int | None = None) -> None:
        self.started_subs: list[tuple[str, int, int]] = []
        self.stopped_subs: list[str] = []
        self.read_many_calls: list[tuple[str | None, int]] = []
        self._snapshot_calls = 0
        self._fail_on_snapshot_call = fail_on_snapshot_call

    def read_many(self, target: str, refs: list[VariableRef], *, batch_mode: str | None = None) -> dict[str, Any]:
        self.read_many_calls.append((batch_mode, len(refs)))
        return {
            "ok": True,
            "values": {ref.canonical: {"value": idx + 1, "type": "i32"} for idx, ref in enumerate(refs)},
            "errors": {},
        }

    def start_cyclic_trace(self, target: str, refs: list[VariableRef], *, interval_ms: int) -> dict[str, Any]:
        sub_id = f"sub-{len(self.started_subs) + 1}"
        self.started_subs.append((sub_id, len(refs), interval_ms))
        return {
            "ok": True,
            "subscription_id": sub_id,
            "active_links": len(refs),
            "event_updates_received": len(refs),
            "denied": {},
        }

    def snapshot_cyclic_trace(self, target: str, subscription_id: str) -> dict[str, Any]:
        self._snapshot_calls += 1
        if self._fail_on_snapshot_call and self._snapshot_calls >= self._fail_on_snapshot_call:
            raise RuntimeError("PVI_CONNECTION_LOST: simulated ARsim crash")
        return {
            "ok": True,
            "subscription_id": subscription_id,
            "values": {f"v{i}": {"value": self._snapshot_calls * 10 + i} for i in range(4)},
            "errors": {},
            "event_updates_received": self._snapshot_calls * 4,
            "active_links": 4,
        }

    def stop_cyclic_trace(self, target: str, subscription_id: str) -> dict[str, Any]:
        self.stopped_subs.append(subscription_id)
        return {"ok": True, "subscription_id": subscription_id, "remaining_links": 0}


def test_trace_manager_sampling_mode_selection_and_cleanup(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("BR_PLC_PVI_BATCH_MODE", raising=False)
    service = _FakeCyclicService()
    mgr = TraceManager(service, root=tmp_path)

    four_refs = [VariableRef(name=f"v{i}", scope="global") for i in range(4)]
    two_refs = four_refs[:2]

    # auto + interval<=50 + >=4 vars => cyclic_push
    started = mgr.start("arsim", four_refs, duration_seconds=1, interval_ms=20, sampling_mode="auto")
    assert started["sampling_mode"] == "cyclic_push"
    assert started["requested_sampling_mode"] == "auto"
    assert started["estimated_min_interval_ms"] == 20
    time.sleep(0.08)
    stopped = mgr.stop(started["trace_id"])
    assert stopped["state"] in {"stopped", "completed"}
    assert stopped["sample_count"] >= 1
    assert stopped["event_updates_received"] >= 4
    assert service.stopped_subs == ["sub-1"]

    # auto + <4 vars => async_batch
    s2 = mgr.start("arsim", two_refs, duration_seconds=1, interval_ms=20, sampling_mode="auto")
    assert s2["sampling_mode"] == "async_batch"
    time.sleep(0.05)
    mgr.stop(s2["trace_id"])
    assert any(mode == "async" for mode, _ in service.read_many_calls)

    # explicit polling_fast => serial batch_mode
    s3 = mgr.start("arsim", two_refs, duration_seconds=1, interval_ms=50, sampling_mode="polling_fast")
    assert s3["sampling_mode"] == "polling_fast"
    time.sleep(0.08)
    mgr.stop(s3["trace_id"])
    assert any(mode == "serial" for mode, _ in service.read_many_calls)

    # invalid sampling_mode rejected
    with pytest.raises(PviTraceError) as exc_info:
        mgr.start("arsim", two_refs, duration_seconds=1, interval_ms=50, sampling_mode="bogus")
    assert exc_info.value.error_code == "TRACE_SAMPLING_MODE_INVALID"


def test_trace_manager_cyclic_push_unlinks_on_exception(tmp_path: Path):
    service = _FakeCyclicService(fail_on_snapshot_call=2)
    mgr = TraceManager(service, root=tmp_path)
    four_refs = [VariableRef(name=f"v{i}", scope="global") for i in range(4)]

    started = mgr.start("arsim", four_refs, duration_seconds=5, interval_ms=20, sampling_mode="cyclic_push")
    final = mgr.wait(started["trace_id"], timeout_s=5.0)
    assert final["state"] == "failed"
    assert final["error_code"] == "PVI_CONNECTION_LOST"
    # Subscription MUST be cleaned up in finally even on crash
    assert service.stopped_subs == ["sub-1"]


def test_windows_high_res_timer_paired_calls_normal_and_exception(monkeypatch):
    calls: list[tuple[str, int]] = []

    class _FakeWinMM:
        def timeBeginPeriod(self, period: int) -> int:
            calls.append(("begin", int(period)))
            return 0

        def timeEndPeriod(self, period: int) -> int:
            calls.append(("end", int(period)))
            return 0

    monkeypatch.setattr("br_plc_toolchain.services.pvi_trace._get_winmm", lambda: _FakeWinMM())

    # Normal exit
    with _WindowsHighResTimer(enabled=True):
        pass
    assert calls == [("begin", 1), ("end", 1)]

    # Exception exit still pairs timeEndPeriod(1)
    calls.clear()
    with pytest.raises(RuntimeError, match="boom"):
        with _WindowsHighResTimer(enabled=True):
            raise RuntimeError("boom")
    assert calls == [("begin", 1), ("end", 1)]

    # Disabled (interval >= 50 ms) makes no winmm calls
    calls.clear()
    with _WindowsHighResTimer(enabled=False):
        pass
    assert calls == []
