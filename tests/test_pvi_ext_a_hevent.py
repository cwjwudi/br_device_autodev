"""Unit tests for Phase 5-A: Win32 hEvent kernel wakeup in async PVI batch read."""

from __future__ import annotations

import os
import struct
import time

import pytest

from br_plc_toolchain.backends.pvi.c_batch import _Win32Event, read_many_async
from br_plc_toolchain.backends.pvi.models import VariableRef
from tests.test_pvi_async_batch_read import _FakePviHarness, _FakePviVariable


@pytest.mark.skipif(os.name != "nt", reason="Win32 Event test requires Windows")
def test_win32_event_raii_signal_and_timeout():
    with _Win32Event() as ev:
        assert ev.valid is True
        assert ev.handle is not None
        # Unsignaled wait times out cleanly
        assert ev.wait(1) is False
        # Signaled wait returns immediately (True) and auto-resets
        ev.set()
        assert ev.wait(50) is True
        assert ev.wait(1) is False
    assert ev.valid is False
    assert ev.handle is None


def test_async_batch_read_uses_kernel_event_without_sleep(monkeypatch):
    harness = _FakePviHarness()
    api = harness.build_api()

    refs = [VariableRef(name="v0", scope="global"), VariableRef(name="v1", scope="global")]
    vars_ = [_FakePviVariable("v0", 10), _FakePviVariable("v1", 20)]
    items = [(r, v, (r.name, v.dataType, True, True)) for r, v in zip(refs, vars_)]

    submitted: list[tuple[int, int]] = []
    orig_req = api.PviXReadRequest
    seen_event_handles: list[object] = []

    class _FakeKernelEvent:
        def __init__(self) -> None:
            self.handle = 0xCAFE
            self.wait_calls: list[int] = []

        def wait(self, timeout_ms: int) -> bool:
            self.wait_calls.append(timeout_ms)
            # Deliver delayed responses on the first kernel wakeup!
            if len(self.wait_calls) == 1:
                for lid, tag in reversed(submitted):
                    harness.enqueue_response(tag=tag, link_id=lid, payload=struct.pack("<i", lid * 10))
                return True
            return False

    fake_ev = _FakeKernelEvent()

    def track_req(h_pvi, link_id, n_access, h_res_msg, res_msg_no, res_param):
        rc = orig_req(h_pvi, link_id, n_access, h_res_msg, res_msg_no, res_param)
        submitted.append((int(link_id), int(res_param)))
        return rc

    orig_next = api.PviXGetNextResponse

    def track_next(h_pvi, pw_param, pl_param, ph_msg, h_event):
        seen_event_handles.append(h_event)
        return orig_next(h_pvi, pw_param, pl_param, ph_msg, h_event)

    api.PviXReadRequest = track_req
    api.PviXGetNextResponse = track_next

    # Ensure time.sleep is NEVER called when wait_event is active
    monkeypatch.setattr(time, "sleep", lambda _: (_ for _ in ()).throw(AssertionError("time.sleep must not be called")))

    results = read_many_async(
        h_pvi=1,
        connection=None,
        items=items,
        target_name="arsim",
        timeout_s=1.0,
        poll_sleep_s=0.05,
        wait_event=fake_ev,
        c_api=api,
    )

    assert [r["value"] for r in results] == [100, 200]
    assert len(fake_ev.wait_calls) == 1
    assert all(h == 0xCAFE for h in seen_event_handles)
