"""PLC-side high-frequency Ring Buffer block-read collector (Phase 5-C).

Reads contiguous channel arrays from a deterministic PLC Task Class (e.g. 1 ms
or 400 us) in a single PVI batch block read every 50-100 ms, reconstructs
wrap-around slices without sample loss, detects overruns and torn reads, and
exports TraceManager-compatible JSONL waveform files.
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Mapping, Sequence

from br_plc_toolchain.backends.pvi import VariableRef, parse_variable_ref


def _to_ref(spec: VariableRef | str) -> VariableRef:
    if isinstance(spec, VariableRef):
        spec.validate()
        return spec
    return parse_variable_ref(str(spec))


@dataclass(frozen=True, slots=True)
class RingBufferSpec:
    """Declarative mapping to a PLC-side ring buffer structure."""

    seq_var: VariableRef | str
    capacity: int
    channels: Mapping[str, VariableRef | str]
    sample_period_us: int = 1000
    timestamp_var: VariableRef | str | None = None

    def validate(self) -> tuple[VariableRef, dict[str, VariableRef], VariableRef | None]:
        if int(self.capacity) < 2:
            raise ValueError("capacity must be at least 2")
        if int(self.sample_period_us) <= 0:
            raise ValueError("sample_period_us must be positive")
        if not self.channels:
            raise ValueError("channels must be a non-empty mapping")
        seq_ref = _to_ref(self.seq_var)
        chan_refs = {str(name): _to_ref(ref) for name, ref in self.channels.items()}
        ts_ref = _to_ref(self.timestamp_var) if self.timestamp_var is not None else None
        return seq_ref, chan_refs, ts_ref


class RingBufferCollector:
    """Stateful block-read collector with wrap-around stitching and torn-read detection."""

    def __init__(
        self,
        service: Any,
        spec: RingBufferSpec,
        *,
        root: Path | None = None,
    ) -> None:
        self.service = service
        self.spec = spec
        self._seq_ref, self._channel_refs, self._ts_ref = spec.validate()
        self._channel_names = list(self._channel_refs.keys())
        self._capacity = int(spec.capacity)
        self._sample_period_us = int(spec.sample_period_us)
        self.root = root or Path(__file__).resolve().parents[3] / "var" / "traces"
        self._last_seq: int | None = None
        self.total_frames: int = 0
        self.overrun_samples: int = 0
        self.torn_reads: int = 0
        self.polls: int = 0

    def reset(self) -> None:
        self._last_seq = None
        self.total_frames = 0
        self.overrun_samples = 0
        self.torn_reads = 0
        self.polls = 0

    def poll_once(
        self,
        target_name: str,
        *,
        include_history: bool = False,
        verify_torn_read: bool = True,
    ) -> dict[str, Any]:
        """Perform one PVI block read and extract all newly written ring-buffer frames."""
        t0 = time.perf_counter()
        self.polls += 1

        seq_before: int | None = None
        if verify_torn_read:
            pre = self.service.read_many(target_name, [self._seq_ref])
            pre_item = (pre.get("values") or {}).get(self._seq_ref.canonical)
            if pre_item is None:
                err = (pre.get("errors") or {}).get(self._seq_ref.canonical, "Failed to read seq_var")
                raise RuntimeError(f"RingBuffer seq_before read failed: {err}")
            seq_before = int(pre_item["value"])

        block_refs: list[VariableRef] = list(self._channel_refs.values())
        if self._ts_ref is not None:
            block_refs.append(self._ts_ref)
        block_refs.append(self._seq_ref)

        res = self.service.read_many(target_name, block_refs)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        values = res.get("values") or {}
        errors = res.get("errors") or {}

        if self._seq_ref.canonical not in values:
            raise RuntimeError(
                f"RingBuffer seq_after read failed: {errors.get(self._seq_ref.canonical, 'unknown error')}"
            )
        seq_after = int(values[self._seq_ref.canonical]["value"])

        # Torn-read check: if PLC wrote >= capacity frames while we were reading arrays,
        # the earliest slots we read may already have been overwritten.
        if seq_before is not None:
            advance_during_read = (seq_after - seq_before) & 0xFFFFFFFF
            if advance_during_read >= self._capacity:
                self.torn_reads += 1
                self._last_seq = seq_after
                return {
                    "ok": False,
                    "torn_read": True,
                    "frames": [],
                    "seq_before": seq_before,
                    "seq_after": seq_after,
                    "poll_ms": round(elapsed_ms, 3),
                }

        channel_arrays: dict[str, Sequence[Any]] = {}
        for name, ref in self._channel_refs.items():
            item = values.get(ref.canonical)
            if item is None:
                raise RuntimeError(
                    f"RingBuffer channel {name!r} ({ref.canonical}) read failed: {errors.get(ref.canonical)}"
                )
            arr = item.get("value")
            if not isinstance(arr, (list, tuple)) or len(arr) < self._capacity:
                raise ValueError(
                    f"RingBuffer channel {name!r} expected sequence of length >= {self._capacity}, "
                    f"got {type(arr).__name__} (len={len(arr) if isinstance(arr, (list, tuple)) else 'n/a'})"
                )
            channel_arrays[name] = arr

        ts_array: Sequence[Any] | None = None
        if self._ts_ref is not None:
            ts_item = values.get(self._ts_ref.canonical)
            if ts_item is not None and isinstance(ts_item.get("value"), (list, tuple)):
                ts_array = ts_item["value"]

        if self._last_seq is None:
            if not include_history:
                self._last_seq = seq_after
                return {
                    "ok": True,
                    "torn_read": False,
                    "frames": [],
                    "seq_before": seq_before,
                    "seq_after": seq_after,
                    "poll_ms": round(elapsed_ms, 3),
                }
            start_seq = max(0, seq_after - self._capacity)
        else:
            delta = (seq_after - self._last_seq) & 0xFFFFFFFF
            if delta == 0:
                return {
                    "ok": True,
                    "torn_read": False,
                    "frames": [],
                    "seq_before": seq_before,
                    "seq_after": seq_after,
                    "poll_ms": round(elapsed_ms, 3),
                }
            if delta > self._capacity:
                self.overrun_samples += delta - self._capacity
                start_seq = (seq_after - self._capacity) & 0xFFFFFFFF
            else:
                start_seq = self._last_seq

        count = (seq_after - start_seq) & 0xFFFFFFFF
        frames: list[dict[str, Any]] = []
        for offset in range(count):
            seq = (start_seq + offset) & 0xFFFFFFFF
            slot = seq % self._capacity
            if ts_array is not None and slot < len(ts_array):
                t_ms = round(float(ts_array[slot]) / 1000.0, 3)
            else:
                t_ms = round((seq * self._sample_period_us) / 1000.0, 3)
            row = [channel_arrays[name][slot] for name in self._channel_names]
            frames.append({"seq": seq, "t_ms": t_ms, "values": row})

        self._last_seq = seq_after
        self.total_frames += len(frames)
        return {
            "ok": True,
            "torn_read": False,
            "frames": frames,
            "seq_before": seq_before,
            "seq_after": seq_after,
            "poll_ms": round(elapsed_ms, 3),
        }

    def collect(
        self,
        target_name: str,
        *,
        duration_seconds: float = 5.0,
        poll_interval_ms: int = 50,
        include_history: bool = False,
        verify_torn_read: bool = True,
        output_path: Path | None = None,
    ) -> dict[str, Any]:
        """Continuously block-read the PLC ring buffer for ``duration_seconds`` and write JSONL."""
        if duration_seconds <= 0:
            raise ValueError("duration_seconds must be positive")
        if poll_interval_ms < 5:
            raise ValueError("poll_interval_ms must be at least 5")

        self.reset()
        trace_id = f"ring-{datetime.now(UTC):%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:8]}"
        path = output_path or (self.root / f"{trace_id}.jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        started_at = datetime.now(UTC)
        header = {
            "kind": "header",
            "trace_id": trace_id,
            "target": target_name,
            "sampling_mode": "plc_ring_buffer",
            "variables": self._channel_names,
            "capacity": self._capacity,
            "sample_period_us": self._sample_period_us,
            "poll_interval_ms": poll_interval_ms,
            "started_at": started_at.isoformat(),
        }

        poll_latencies_ms: list[float] = []
        t_start = time.perf_counter()
        deadline = t_start + float(duration_seconds)
        next_poll = t_start

        with path.open("w", encoding="utf-8") as stream:
            stream.write(json.dumps(header, ensure_ascii=False, separators=(",", ":")) + "\n")
            first_poll = True
            while True:
                now = time.perf_counter()
                if not first_poll and now >= deadline:
                    break
                wait_s = next_poll - now
                if wait_s > 0:
                    time.sleep(min(wait_s, max(0.0, deadline - now)))
                    continue

                res = self.poll_once(
                    target_name,
                    include_history=(include_history if first_poll else False),
                    verify_torn_read=verify_torn_read,
                )
                first_poll = False
                poll_latencies_ms.append(float(res["poll_ms"]))
                for frame in res["frames"]:
                    sample_rec = {
                        "kind": "sample",
                        "seq": frame["seq"],
                        "t_ms": frame["t_ms"],
                        "values": frame["values"],
                        "errors": [],
                    }
                    stream.write(json.dumps(sample_rec, ensure_ascii=False, separators=(",", ":")) + "\n")
                stream.flush()
                next_poll += poll_interval_ms / 1000.0
                if time.perf_counter() > next_poll:
                    next_poll = time.perf_counter() + poll_interval_ms / 1000.0

            elapsed_s = max(0.001, time.perf_counter() - t_start)
            avg_poll_ms = (
                sum(poll_latencies_ms) / len(poll_latencies_ms) if poll_latencies_ms else 0.0
            )
            total_comm_ms = sum(poll_latencies_ms)
            eff_ms_per_frame = (
                total_comm_ms / self.total_frames if self.total_frames > 0 else 0.0
            )
            footer = {
                "kind": "footer",
                "state": "completed",
                "sampling_mode": "plc_ring_buffer",
                "sample_count": self.total_frames,
                "overrun_samples": self.overrun_samples,
                "torn_reads": self.torn_reads,
                "polls": self.polls,
                "avg_poll_ms": round(avg_poll_ms, 3),
                "effective_ms_per_frame": round(eff_ms_per_frame, 4),
                "ended_at": datetime.now(UTC).isoformat(),
            }
            stream.write(json.dumps(footer, ensure_ascii=False, separators=(",", ":")) + "\n")

        return {
            "ok": True,
            "trace_id": trace_id,
            "target": target_name,
            "sampling_mode": "plc_ring_buffer",
            "variables": self._channel_names,
            "sample_period_us": self._sample_period_us,
            "capacity": self._capacity,
            "total_frames": self.total_frames,
            "overrun_samples": self.overrun_samples,
            "torn_reads": self.torn_reads,
            "polls": self.polls,
            "avg_poll_ms": round(avg_poll_ms, 3),
            "effective_ms_per_frame": round(eff_ms_per_frame, 4),
            "effective_sample_rate_hz": round(self.total_frames / elapsed_s, 1),
            "elapsed_seconds": round(elapsed_s, 3),
            "trace_file": str(path.resolve()),
        }
