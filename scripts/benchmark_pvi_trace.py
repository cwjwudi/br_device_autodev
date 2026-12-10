"""Standard high-frequency PVI Trace throughput benchmark (Phase 3 / Phase 5).

Measures raw batch read latency (P50/P95/P99 for serial vs async_batch) and
TraceManager end-to-end interval, drop rate, and CPU usage across variable
counts (e.g. 32, 64, 128), requested intervals (e.g. 20, 50 ms), and sampling
modes (e.g. async_batch, cyclic_push, polling_fast) against a running ARsim target.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from br_plc_toolchain import PviClient, VariableRef


def _percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    rank = (pct / 100.0) * (len(sorted_values) - 1)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return sorted_values[low]
    return sorted_values[low] + (sorted_values[high] - sorted_values[low]) * (rank - low)


def _discover_readable_variables(client: PviClient, max_count: int) -> list[VariableRef]:
    refs: list[VariableRef] = []
    seen: set[str] = set()

    def _try_add(ref: VariableRef) -> None:
        if len(refs) >= max_count or ref.canonical in seen:
            return
        seen.add(ref.canonical)
        refs.append(ref)

    globals_res = client.list_variables(scope="global", limit=500)
    for name in globals_res.get("variables", []):
        if len(refs) >= max_count:
            break
        ref = VariableRef(name=name, scope="global")
        try:
            info = client.variable_info(ref, expand=True, max_depth=3, max_fields=max_count - len(refs))
        except Exception:
            continue
        if info.get("expanded") and info.get("fields"):
            for fld in info["fields"]:
                if fld.get("readable", True):
                    _try_add(VariableRef(name=fld["name"], scope="global"))
        elif info.get("readable", True) and not info.get("is_structure") and not info.get("is_array"):
            _try_add(ref)

    if len(refs) < max_count:
        tasks_res = client.list_tasks()
        for task in tasks_res.get("tasks", []):
            if len(refs) >= max_count:
                break
            try:
                vars_res = client.list_variables(scope="task", task=task, limit=200)
            except Exception:
                continue
            for name in vars_res.get("variables", []):
                if len(refs) >= max_count:
                    break
                ref = VariableRef(name=name, scope="task", task=task)
                try:
                    info = client.variable_info(ref, expand=True, max_depth=3, max_fields=max_count - len(refs))
                except Exception:
                    continue
                if info.get("expanded") and info.get("fields"):
                    for fld in info["fields"]:
                        if fld.get("readable", True):
                            _try_add(VariableRef(name=fld["name"], scope="task", task=task))
                elif info.get("readable", True) and not info.get("is_structure") and not info.get("is_array"):
                    _try_add(ref)

    return refs[:max_count]


def _measure_raw_reads(
    client: PviClient,
    refs: list[VariableRef],
    *,
    batch_mode: str,
    rounds: int = 50,
) -> dict[str, Any]:
    latencies: list[float] = []
    last_values: dict[str, Any] = {}
    for _ in range(rounds):
        t0 = time.perf_counter()
        res = client.read_many(refs, batch_mode=batch_mode)
        latencies.append((time.perf_counter() - t0) * 1000.0)
        last_values = {k: v.get("value") for k, v in (res.get("values") or {}).items()}
    latencies.sort()
    return {
        "batch_mode": batch_mode,
        "rounds": rounds,
        "p50_ms": round(_percentile(latencies, 50), 3),
        "p95_ms": round(_percentile(latencies, 95), 3),
        "p99_ms": round(_percentile(latencies, 99), 3),
        "mean_ms": round(statistics.mean(latencies), 3) if latencies else 0.0,
        "sample_values": last_values,
    }


def run_benchmark(
    *,
    ip: str,
    toolchain: str,
    counts: list[int],
    intervals_ms: list[int],
    modes: list[str],
    duration_seconds: int,
    isolate_process: bool,
    compare_serial: bool,
    raw_rounds: int,
    output_path: Path | None,
) -> dict[str, Any]:
    max_needed = max(counts)
    results: list[dict[str, Any]] = []
    raw_comparisons: list[dict[str, Any]] = []

    with PviClient.from_target(
        ip=ip,
        name="bench_arsim",
        declared_role="arsim",
        toolchain=toolchain,
        isolate_process=isolate_process,
    ) as client:
        health = client.health()
        all_refs = _discover_readable_variables(client, max_needed)
        if not all_refs:
            raise RuntimeError(f"No readable variables discovered on target {ip}")

        for count in counts:
            active_refs = all_refs[: min(count, len(all_refs))]
            # Warmup PVI variable handles so steady-state throughput is measured
            client.read_many(active_refs, batch_mode="async")

            async_raw = _measure_raw_reads(client, active_refs, batch_mode="async", rounds=raw_rounds)
            comp_entry: dict[str, Any] = {
                "requested_variables": count,
                "actual_variables": len(active_refs),
                "async_p50_ms": async_raw["p50_ms"],
                "async_p95_ms": async_raw["p95_ms"],
                "async_p99_ms": async_raw["p99_ms"],
            }
            if compare_serial:
                serial_raw = _measure_raw_reads(client, active_refs, batch_mode="serial", rounds=raw_rounds)
                comp_entry.update(
                    {
                        "serial_p50_ms": serial_raw["p50_ms"],
                        "serial_p95_ms": serial_raw["p95_ms"],
                        "serial_p99_ms": serial_raw["p99_ms"],
                        "speedup_p50": round(
                            serial_raw["p50_ms"] / async_raw["p50_ms"], 2
                        )
                        if async_raw["p50_ms"] > 0
                        else None,
                        "keys_match": set(serial_raw["sample_values"].keys())
                        == set(async_raw["sample_values"].keys()),
                    }
                )
            raw_comparisons.append(comp_entry)

            for sampling_mode in modes:
                for interval in intervals_ms:
                    wall_t0 = time.perf_counter()
                    cpu_t0 = time.process_time()
                    started = client.start_trace(
                        active_refs,
                        duration_seconds=duration_seconds,
                        interval_ms=interval,
                        sampling_mode=sampling_mode,
                    )
                    summary = client.wait_trace(started["trace_id"], timeout_s=duration_seconds + 20.0)
                    cpu_elapsed = time.process_time() - cpu_t0
                    wall_elapsed = max(0.001, time.perf_counter() - wall_t0)
                    cpu_pct = round((cpu_elapsed / wall_elapsed) * 100.0, 2)

                    trace_file = Path(summary["trace_file"])
                    deltas: list[float] = []
                    prev_t: int | None = None
                    if trace_file.is_file():
                        for line in trace_file.read_text(encoding="utf-8").splitlines():
                            rec = json.loads(line)
                            if rec.get("kind") == "sample":
                                t_ms = int(rec["t_ms"])
                                if prev_t is not None:
                                    deltas.append(float(t_ms - prev_t))
                                prev_t = t_ms
                    deltas.sort()
                    total_expected = summary["sample_count"] + summary["dropped_samples"]
                    drop_rate = (
                        (summary["dropped_samples"] / total_expected) * 100.0
                        if total_expected > 0
                        else 0.0
                    )
                    entry = {
                        "requested_variables": count,
                        "actual_variables": len(active_refs),
                        "requested_interval_ms": interval,
                        "requested_sampling_mode": sampling_mode,
                        "effective_sampling_mode": summary.get("sampling_mode"),
                        "duration_seconds": duration_seconds,
                        "isolate_process": isolate_process,
                        "raw_read_p50_ms": async_raw["p50_ms"],
                        "raw_read_p95_ms": async_raw["p95_ms"],
                        "raw_read_p99_ms": async_raw["p99_ms"],
                        "sample_count": summary["sample_count"],
                        "dropped_samples": summary["dropped_samples"],
                        "drop_rate_pct": round(drop_rate, 2),
                        "interval_p50_ms": round(_percentile(deltas, 50), 3),
                        "interval_p95_ms": round(_percentile(deltas, 95), 3),
                        "interval_p99_ms": round(_percentile(deltas, 99), 3),
                        "interval_mean_ms": round(statistics.mean(deltas), 3) if deltas else 0.0,
                        "event_updates_received": summary.get("event_updates_received", 0),
                        "cpu_pct_single_core": cpu_pct,
                        "error_count": summary["error_count"],
                        "trace_file": summary["trace_file"],
                    }
                    results.append(entry)

    payload = {
        "timestamp": datetime.now(UTC).isoformat(),
        "ip": ip,
        "toolchain": toolchain,
        "isolate_process": isolate_process,
        "discovered_variables": len(all_refs),
        "cpu_type": (health.get("cpu_type") or {}).get("value") if isinstance(health.get("cpu_type"), dict) else None,
        "ar_version": (health.get("ar_version") or {}).get("value") if isinstance(health.get("ar_version"), dict) else None,
        "raw_read_comparisons": raw_comparisons,
        "benchmarks": results,
    }
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark PVI Trace throughput on ARsim.")
    parser.add_argument("--ip", default="127.0.0.1", help="Target ARsim IP address.")
    parser.add_argument("--toolchain", default="as6_default", help="Toolchain ID in toolchains.json.")
    parser.add_argument("--counts", default="32,64,128", help="Comma-separated variable counts.")
    parser.add_argument("--intervals", default="20,50", help="Comma-separated intervals in ms.")
    parser.add_argument(
        "--modes",
        default="async_batch,cyclic_push",
        help="Comma-separated sampling modes (auto, cyclic_push, async_batch, polling_fast).",
    )
    parser.add_argument("--duration", type=int, default=10, help="Duration in seconds per cell.")
    parser.add_argument("--raw-rounds", type=int, default=50, help="Raw read_many rounds per count.")
    parser.add_argument("--compare-serial", action="store_true", help="Also benchmark serial baseline.")
    parser.add_argument("--isolate-process", action="store_true", help="Benchmark with SubprocessPviWorker.")
    parser.add_argument("--output", default="", help="Optional path to write JSON benchmark report.")
    args = parser.parse_args()

    counts = [int(x.strip()) for x in args.counts.split(",") if x.strip()]
    intervals = [int(x.strip()) for x in args.intervals.split(",") if x.strip()]
    modes = [x.strip() for x in args.modes.split(",") if x.strip()]
    output_path = Path(args.output) if args.output else None

    report = run_benchmark(
        ip=args.ip,
        toolchain=args.toolchain,
        counts=counts,
        intervals_ms=intervals,
        modes=modes,
        duration_seconds=args.duration,
        isolate_process=args.isolate_process,
        compare_serial=args.compare_serial,
        raw_rounds=args.raw_rounds,
        output_path=output_path,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
