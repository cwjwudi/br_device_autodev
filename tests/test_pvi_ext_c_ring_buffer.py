"""Unit and fault-injection tests for Phase 5-C: PLC-side Ring Buffer block collector."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from br_plc_toolchain.backends.pvi import VariableRef
from br_plc_toolchain.services.pvi_ring_buffer import RingBufferCollector, RingBufferSpec


class _SimulatedPlcRingBuffer:
    """Simulates a 1 ms (1000 Hz) deterministic PLC Task Class writing into a ring buffer."""

    def __init__(self, capacity: int = 256, sample_period_us: int = 1000) -> None:
        self.capacity = capacity
        self.sample_period_us = sample_period_us
        self.seq = 0
        self.timestamps = [0] * capacity
        self.ch0 = [0.0] * capacity
        self.ch1 = [0] * capacity
        self.advance_on_block_read = 0

    def step(self, frames: int) -> None:
        for _ in range(frames):
            slot = self.seq % self.capacity
            self.timestamps[slot] = self.seq * self.sample_period_us
            self.ch0[slot] = round(self.seq * 0.25, 3)
            self.ch1[slot] = self.seq * 10
            self.seq += 1

    def read_many(self, target: str, refs: list[VariableRef]) -> dict[str, Any]:
        # If simulating a torn read, advance PLC counter during array block read.
        if len(refs) > 1 and self.advance_on_block_read > 0:
            self.step(self.advance_on_block_read)
        mapping = {
            "gTraceRing.SeqNo": self.seq,
            "gTraceRing.TimestampsUs": list(self.timestamps),
            "gTraceRing.Ch0": list(self.ch0),
            "gTraceRing.Ch1": list(self.ch1),
        }
        return {
            "ok": True,
            "values": {ref.canonical: {"value": mapping[ref.canonical]} for ref in refs},
            "errors": {},
        }


def test_ring_buffer_lossless_wraparound_1000hz(tmp_path: Path):
    plc = _SimulatedPlcRingBuffer(capacity=128, sample_period_us=1000)
    spec = RingBufferSpec(
        seq_var="gTraceRing.SeqNo",
        capacity=128,
        sample_period_us=1000,
        timestamp_var="gTraceRing.TimestampsUs",
        channels={"pos": "gTraceRing.Ch0", "state": "gTraceRing.Ch1"},
    )
    collector = RingBufferCollector(plc, spec, root=tmp_path)

    # Establish baseline at seq=10
    plc.step(10)
    r0 = collector.poll_once("arsim", include_history=False)
    assert r0["ok"] is True and r0["frames"] == []

    # Simulate 20 polls x 50 frames = 1000 deterministic 1 ms frames (>7 full wraparounds!)
    collected_frames: list[dict[str, Any]] = []
    for _ in range(20):
        plc.step(50)
        res = collector.poll_once("arsim")
        assert res["ok"] is True and res["torn_read"] is False
        collected_frames.extend(res["frames"])

    assert len(collected_frames) == 1000
    assert collector.total_frames == 1000
    assert collector.overrun_samples == 0
    assert collector.torn_reads == 0

    # Verify exact sequence continuity, timestamps, and channel values across wraparounds
    for i, frame in enumerate(collected_frames):
        expected_seq = 10 + i
        assert frame["seq"] == expected_seq
        assert frame["t_ms"] == pytest.approx(expected_seq * 1.0)
        assert frame["values"] == [round(expected_seq * 0.25, 3), expected_seq * 10]


def test_ring_buffer_overrun_and_torn_read_detection(tmp_path: Path):
    plc = _SimulatedPlcRingBuffer(capacity=64, sample_period_us=1000)
    spec = RingBufferSpec(
        seq_var="gTraceRing.SeqNo",
        capacity=64,
        channels={"pos": "gTraceRing.Ch0"},
    )
    collector = RingBufferCollector(plc, spec, root=tmp_path)

    plc.step(10)
    collector.poll_once("arsim", include_history=False)

    # Overrun: PLC advances 100 frames (> capacity 64) between polls
    plc.step(100)
    res_over = collector.poll_once("arsim")
    assert res_over["ok"] is True
    assert len(res_over["frames"]) == 64
    assert collector.overrun_samples == 36
    assert res_over["frames"][0]["seq"] == 110 - 64
    assert res_over["frames"][-1]["seq"] == 109

    # Torn read: PLC advances >= capacity frames *during* the block read itself
    plc.advance_on_block_read = 70
    res_torn = collector.poll_once("arsim", verify_torn_read=True)
    assert res_torn["ok"] is False
    assert res_torn["torn_read"] is True
    assert res_torn["frames"] == []
    assert collector.torn_reads == 1

    # Recovery on next clean poll
    plc.advance_on_block_read = 0
    plc.step(5)
    res_ok = collector.poll_once("arsim", verify_torn_read=True)
    assert res_ok["ok"] is True and len(res_ok["frames"]) == 5


def test_ring_buffer_collect_exports_jsonl(tmp_path: Path):
    plc = _SimulatedPlcRingBuffer(capacity=64, sample_period_us=1000)
    plc.step(30)
    spec = RingBufferSpec(
        seq_var="gTraceRing.SeqNo",
        capacity=64,
        sample_period_us=1000,
        timestamp_var="gTraceRing.TimestampsUs",
        channels={"pos": "gTraceRing.Ch0", "state": "gTraceRing.Ch1"},
    )

    # Advance 15 frames on every poll call so collect() accumulates frames cleanly
    orig_read_many = plc.read_many

    def stepping_read_many(target, refs):
        if len(refs) == 1:  # seq_before
            plc.step(15)
        return orig_read_many(target, refs)

    plc.read_many = stepping_read_many  # type: ignore[method-assign]

    collector = RingBufferCollector(plc, spec, root=tmp_path)
    summary = collector.collect(
        "arsim",
        duration_seconds=0.12,
        poll_interval_ms=25,
        include_history=True,
    )
    assert summary["ok"] is True
    assert summary["total_frames"] >= 45
    assert summary["overrun_samples"] == 0
    assert summary["torn_reads"] == 0

    lines = Path(summary["trace_file"]).read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[0])["kind"] == "header"
    assert json.loads(lines[0])["sampling_mode"] == "plc_ring_buffer"
    assert json.loads(lines[-1])["kind"] == "footer"
    assert json.loads(lines[-1])["sample_count"] == summary["total_frames"]
