"""Unit tests for Phase 5-B: 5-10 ms high-frequency Trace scheduling and validation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from br_plc_toolchain.backends.pvi.models import VariableRef
from br_plc_toolchain.services.pvi_trace import MIN_INTERVAL_MS, PviTraceError, TraceManager
from tests.test_pvi_cyclic_trace import _FakeCyclicService


def test_high_frequency_5ms_and_10ms_accepted_and_below_5ms_rejected(tmp_path: Path):
    assert MIN_INTERVAL_MS == 5
    service = _FakeCyclicService()
    mgr = TraceManager(service, root=tmp_path)
    refs = [VariableRef(name=f"v{i}", scope="global") for i in range(4)]

    with pytest.raises(PviTraceError) as exc_info:
        mgr.start("arsim", refs, duration_seconds=1, interval_ms=4)
    assert exc_info.value.error_code == "TRACE_INTERVAL_INVALID"

    # 5 ms cyclic_push runs cleanly with low jitter
    s5 = mgr.start("arsim", refs, duration_seconds=1, interval_ms=5, sampling_mode="auto")
    assert s5["sampling_mode"] == "cyclic_push"
    assert s5["estimated_min_interval_ms"] == 5
    final5 = mgr.wait(s5["trace_id"], timeout_s=5.0)
    assert final5["state"] == "completed"
    # At 5 ms over 1s we expect ~180-200 samples
    assert final5["sample_count"] >= 120
    assert final5["error_count"] == 0

    # Verify monotonic t_ms progression in JSONL
    lines = Path(final5["trace_file"]).read_text(encoding="utf-8").splitlines()
    samples = [json.loads(line) for line in lines if json.loads(line).get("kind") == "sample"]
    deltas = [samples[i]["t_ms"] - samples[i - 1]["t_ms"] for i in range(1, len(samples))]
    deltas.sort()
    p50 = deltas[len(deltas) // 2]
    assert 4 <= p50 <= 7

    # 10 ms cyclic_push
    s10 = mgr.start("arsim", refs, duration_seconds=1, interval_ms=10, sampling_mode="auto")
    assert s10["sampling_mode"] == "cyclic_push"
    final10 = mgr.wait(s10["trace_id"], timeout_s=5.0)
    assert final10["state"] == "completed"
    assert final10["sample_count"] >= 75
    mgr.close()
