"""Background, read-only Runtime PVI trace collection."""

from __future__ import annotations

import ctypes
import inspect
import json
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from br_plc_toolchain.backends.pvi import VariableRef
from br_plc_toolchain.backends.pvi.c_batch import get_batch_read_mode
from br_plc_toolchain.services.runtime_pvi import validate_target_name


TRACE_STATES = {"running", "completed", "stopped", "failed", "expired"}
VALID_SAMPLING_MODES = ("auto", "cyclic_push", "async_batch", "polling_fast")
DEFAULT_DURATION_SECONDS = 30
MAX_DURATION_SECONDS = 600
DEFAULT_INTERVAL_MS = 500
MIN_INTERVAL_MS = 5
MAX_VARIABLES = 128
MAX_SAMPLES = 30_000
MAX_FILE_BYTES = 50 * 1024 * 1024
RETENTION_DAYS = 7


_REAL_MONOTONIC = time.monotonic


def _now() -> float:
    """Return high-resolution monotonic time, honoring monkeypatched time.monotonic."""
    if time.monotonic is not _REAL_MONOTONIC:
        return time.monotonic()
    return time.perf_counter()


def _get_winmm() -> Any:
    """Return ctypes.windll.winmm on Windows (separate helper for unit testing)."""
    if os.name != "nt":
        return None
    return getattr(ctypes, "windll", None) and ctypes.windll.winmm


class _WindowsHighResTimer:
    """Context manager pairing ``timeBeginPeriod(1)`` and ``timeEndPeriod(1)``."""

    def __init__(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        self._winmm: Any = None
        self._active = False

    def __enter__(self) -> "_WindowsHighResTimer":
        if not self._enabled:
            return self
        winmm = _get_winmm()
        if winmm is None:
            return self
        try:
            rc = int(winmm.timeBeginPeriod(1))
            if rc == 0:
                self._winmm = winmm
                self._active = True
        except Exception:
            self._active = False
        return self

    def __exit__(self, *_: object) -> None:
        if self._active and self._winmm is not None:
            self._active = False
            try:
                self._winmm.timeEndPeriod(1)
            except Exception:
                pass


class PviTraceError(RuntimeError):
    def __init__(self, message: str, *, error_code: str = "PVI_TRACE_ERROR", retryable: bool = False):
        super().__init__(message)
        self.error_code = error_code
        self.retryable = retryable


@dataclass
class _Trace:
    trace_id: str
    target: str
    refs: list[VariableRef]
    duration_seconds: int
    interval_ms: int
    path: Path
    started_at: datetime
    started_monotonic: float
    sampling_mode: str = "polling_fast"
    requested_sampling_mode: str = "auto"
    stop_event: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None
    state: str = "running"
    sample_count: int = 0
    dropped_samples: int = 0
    error_count: int = 0
    event_updates_received: int = 0
    last_sample: list[Any] | None = None
    last_sample_monotonic: float | None = None
    actual_interval_ms: float | None = None
    error_code: str | None = None
    end_at: datetime | None = None
    lock: threading.RLock = field(default_factory=threading.RLock)

    @property
    def variable_names(self) -> list[str]:
        return [ref.canonical for ref in self.refs]


class TraceManager:
    """Own trace lifecycle and files independently from MCP request workers."""

    def __init__(self, service: Any, root: Path | None = None):
        self.service = service
        self.root = root or Path(__file__).resolve().parents[3] / "var" / "traces"
        self._lock = threading.RLock()
        self._traces: dict[str, _Trace] = {}

    def _cleanup_expired_files(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        cutoff = time.time() - RETENTION_DAYS * 24 * 60 * 60
        for path in self.root.glob("trace-*.jsonl"):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
            except OSError:
                continue

    @staticmethod
    def _unique_refs(refs: list[VariableRef]) -> list[VariableRef]:
        unique: list[VariableRef] = []
        seen: set[str] = set()
        for ref in refs:
            ref.validate()
            if ref.canonical not in seen:
                seen.add(ref.canonical)
                unique.append(ref)
        return unique

    def _supports_cyclic_push(self) -> bool:
        return (
            callable(getattr(self.service, "start_cyclic_trace", None))
            and callable(getattr(self.service, "snapshot_cyclic_trace", None))
            and callable(getattr(self.service, "stop_cyclic_trace", None))
        )

    def _read_many_accepts_batch_mode(self) -> bool:
        fn = getattr(self.service, "read_many", None)
        if not callable(fn):
            return False
        try:
            sig = inspect.signature(fn)
        except (TypeError, ValueError):
            return False
        if "batch_mode" in sig.parameters:
            return True
        return any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())

    def _resolve_sampling_mode(
        self,
        requested: str,
        *,
        interval_ms: int,
        variable_count: int,
    ) -> str:
        mode = str(requested or "auto").strip().lower()
        if mode not in VALID_SAMPLING_MODES:
            raise PviTraceError(
                f"sampling_mode must be one of {', '.join(VALID_SAMPLING_MODES)}",
                error_code="TRACE_SAMPLING_MODE_INVALID",
            )
        if mode == "cyclic_push":
            if not self._supports_cyclic_push():
                raise PviTraceError(
                    "cyclic_push sampling mode is not supported by the active PVI service",
                    error_code="TRACE_SAMPLING_MODE_UNSUPPORTED",
                )
            return "cyclic_push"
        if mode in {"async_batch", "polling_fast"}:
            return mode

        # mode == "auto"
        if interval_ms <= 50 and variable_count >= 4 and self._supports_cyclic_push():
            return "cyclic_push"
        if get_batch_read_mode() == "async":
            return "async_batch"
        return "polling_fast"

    @staticmethod
    def _estimate_min_interval_ms(sampling_mode: str, variable_count: int) -> int:
        if sampling_mode == "cyclic_push":
            return MIN_INTERVAL_MS
        if sampling_mode == "async_batch":
            return max(MIN_INTERVAL_MS, int(round(12.0 + variable_count * 0.25)))
        return max(MIN_INTERVAL_MS, int(round(variable_count * 15.5)))

    def start(
        self,
        target: str,
        refs: list[VariableRef],
        *,
        duration_seconds: int = DEFAULT_DURATION_SECONDS,
        interval_ms: int = DEFAULT_INTERVAL_MS,
        sampling_mode: str = "auto",
    ) -> dict[str, Any]:
        validate_target_name(target)
        if not 1 <= duration_seconds <= MAX_DURATION_SECONDS:
            raise PviTraceError(
                f"duration_seconds must be between 1 and {MAX_DURATION_SECONDS}",
                error_code="TRACE_DURATION_INVALID",
            )
        if interval_ms < MIN_INTERVAL_MS:
            raise PviTraceError(
                f"interval_ms must be at least {MIN_INTERVAL_MS}",
                error_code="TRACE_INTERVAL_INVALID",
            )
        unique = self._unique_refs(refs)
        if not unique:
            raise PviTraceError("variables must be a non-empty array", error_code="TRACE_VARIABLES_REQUIRED")
        if len(unique) > MAX_VARIABLES:
            raise PviTraceError(
                f"a trace may contain at most {MAX_VARIABLES} variables",
                error_code="TRACE_VARIABLE_LIMIT",
            )
        requested_mode = str(sampling_mode or "auto").strip().lower()
        effective_mode = self._resolve_sampling_mode(
            requested_mode,
            interval_ms=interval_ms,
            variable_count=len(unique),
        )
        with self._lock:
            for trace in self._traces.values():
                with trace.lock:
                    if trace.target == target and trace.state == "running":
                        raise PviTraceError(
                            f"target {target!r} already has an active trace",
                            error_code="TRACE_ALREADY_RUNNING",
                        )
            self._cleanup_expired_files()
            trace_id = f"trace-{datetime.now(UTC):%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:8]}"
            path = self.root / f"{trace_id}.jsonl"
            now = datetime.now(UTC)
            trace = _Trace(
                trace_id=trace_id,
                target=target,
                refs=unique,
                duration_seconds=duration_seconds,
                interval_ms=interval_ms,
                path=path,
                started_at=now,
                started_monotonic=_now(),
                sampling_mode=effective_mode,
                requested_sampling_mode=requested_mode,
            )
            header = {
                "kind": "header",
                "trace_id": trace_id,
                "target": target,
                "variables": trace.variable_names,
                "types": [None] * len(unique),
                "requested_interval_ms": interval_ms,
                "sampling_mode": effective_mode,
                "requested_sampling_mode": requested_mode,
                "duration_seconds": duration_seconds,
                "started_at": now.isoformat(),
            }
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(header, ensure_ascii=False) + "\n", encoding="utf-8")
            trace.thread = threading.Thread(
                target=self._run,
                args=(trace,),
                name=f"pvi-trace-{trace_id}",
                daemon=True,
            )
            self._traces[trace_id] = trace
            trace.thread.start()
        return self._summary(trace)

    def _append(self, trace: _Trace, payload: dict[str, Any]) -> bool:
        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
        with trace.path.open("a", encoding="utf-8") as stream:
            stream.write(line)
            stream.flush()
        try:
            return trace.path.stat().st_size <= MAX_FILE_BYTES
        except OSError:
            return False

    @staticmethod
    def _error_code(message: str) -> str | None:
        for code in (
            "PVI_OPERATION_TIMEOUT",
            "PVI_WORKER_DIRTY",
            "PVI_TARGET_STATE_UNKNOWN",
            "PVI_CONNECTION_LOST",
        ):
            if message.startswith(code):
                return code
        return None

    def _collect_sample(
        self,
        trace: _Trace,
        *,
        subscription_id: str | None,
        denied_errors: dict[str, str],
        supports_batch_mode_arg: bool,
    ) -> tuple[list[Any], list[dict[str, Any]], str | None, int]:
        errors: list[dict[str, Any]] = []
        event_updates = 0
        try:
            if trace.sampling_mode == "cyclic_push":
                if subscription_id is not None:
                    result = self.service.snapshot_cyclic_trace(trace.target, subscription_id)
                    values = result.get("values") or {}
                    snap_errors = dict(denied_errors)
                    snap_errors.update(result.get("errors") or {})
                    event_updates = int(result.get("event_updates_received") or 0)
                else:
                    values = {}
                    snap_errors = dict(denied_errors)
            else:
                if supports_batch_mode_arg:
                    batch_mode = "serial" if trace.sampling_mode == "polling_fast" else "async"
                    result = self.service.read_many(trace.target, trace.refs, batch_mode=batch_mode)
                else:
                    result = self.service.read_many(trace.target, trace.refs)
                values = result.get("values") or {}
                snap_errors = result.get("errors") or {}

            row_values: list[Any] = []
            for ref in trace.refs:
                name = ref.canonical
                item = values.get(name)
                if item is not None:
                    row_values.append(item.get("value"))
                else:
                    row_values.append(None)
                    errors.append(
                        {
                            "variable": name,
                            "error": snap_errors.get(name, "PVI read failed"),
                        }
                    )
            critical = next(
                (self._error_code(str(item.get("error", ""))) for item in errors),
                None,
            )
            return row_values, errors, critical, event_updates
        except Exception as exc:  # the sample is retained, target state is not guessed
            row_values = [None] * len(trace.refs)
            errors = [{"variable": name, "error": str(exc)} for name in trace.variable_names]
            critical = self._error_code(str(exc)) or "PVI_TARGET_STATE_UNKNOWN"
            return row_values, errors, critical, event_updates

    def _run(self, trace: _Trace) -> None:
        next_deadline = trace.started_monotonic
        stream = None
        bytes_written = 0
        subscription_id: str | None = None
        denied_errors: dict[str, str] = {}
        supports_batch_mode_arg = self._read_many_accepts_batch_mode()

        with _WindowsHighResTimer(enabled=(trace.interval_ms < 50)):
            try:
                try:
                    bytes_written = trace.path.stat().st_size
                except OSError:
                    bytes_written = 0
                stream = trace.path.open("a", encoding="utf-8")

                if trace.sampling_mode == "cyclic_push":
                    try:
                        sub_info = self.service.start_cyclic_trace(
                            trace.target,
                            trace.refs,
                            interval_ms=trace.interval_ms,
                        )
                        subscription_id = sub_info.get("subscription_id")
                        denied_errors = dict(sub_info.get("denied") or {})
                        with trace.lock:
                            trace.event_updates_received = int(sub_info.get("event_updates_received") or 0)
                        # Align sampling clock after subscription link wait so the first
                        # interval does not artificially report dropped samples.
                        next_deadline = _now()
                    except Exception as exc:
                        critical = self._error_code(str(exc)) or "PVI_TARGET_STATE_UNKNOWN"
                        with trace.lock:
                            trace.state = "failed"
                            trace.error_code = critical
                            trace.error_count += len(trace.refs)
                        return

                while True:
                    if trace.stop_event.is_set():
                        with trace.lock:
                            trace.state = "stopped"
                        break
                    now = _now()
                    elapsed = now - trace.started_monotonic
                    if elapsed >= trace.duration_seconds:
                        with trace.lock:
                            trace.state = "completed"
                        break
                    with trace.lock:
                        if trace.sample_count >= MAX_SAMPLES:
                            trace.state = "expired"
                            break
                    wait_s = next_deadline - now
                    if wait_s > 0:
                        if trace.interval_ms <= 10 and time.monotonic is _REAL_MONOTONIC:
                            # Sleep for the coarse portion and spin the final <=1.5 ms
                            # so 5-10 ms traces avoid OS scheduler overshoot.
                            if wait_s > 0.002:
                                trace.stop_event.wait(wait_s - 0.0015)
                                continue
                            while _now() < next_deadline and not trace.stop_event.is_set():
                                pass
                            if trace.stop_event.is_set():
                                continue
                        else:
                            trace.stop_event.wait(wait_s)
                            continue

                    sample_started = _now()
                    row_values, errors, critical, event_updates = self._collect_sample(
                        trace,
                        subscription_id=subscription_id,
                        denied_errors=denied_errors,
                        supports_batch_mode_arg=supports_batch_mode_arg,
                    )

                    t_ms = max(0, int((sample_started - trace.started_monotonic) * 1000))
                    sample_payload = {
                        "kind": "sample",
                        "t_ms": t_ms,
                        "values": row_values,
                        "errors": errors,
                    }
                    line = json.dumps(sample_payload, ensure_ascii=False, separators=(",", ":")) + "\n"
                    stream.write(line)
                    stream.flush()
                    bytes_written += len(line.encode("utf-8"))
                    if bytes_written > MAX_FILE_BYTES:
                        with trace.lock:
                            trace.state = "expired"
                            trace.error_code = "TRACE_FILE_LIMIT"
                        break
                    with trace.lock:
                        trace.sample_count += 1
                        trace.error_count += len(errors)
                        if event_updates > trace.event_updates_received:
                            trace.event_updates_received = event_updates
                        trace.last_sample = row_values
                        if trace.last_sample_monotonic is not None:
                            trace.actual_interval_ms = (sample_started - trace.last_sample_monotonic) * 1000
                        trace.last_sample_monotonic = sample_started
                        if critical:
                            trace.state = "failed"
                            trace.error_code = critical
                    if critical:
                        break

                    next_deadline += trace.interval_ms / 1000
                    current = _now()
                    if current > next_deadline:
                        skipped = int((current - next_deadline) / (trace.interval_ms / 1000)) + 1
                        with trace.lock:
                            trace.dropped_samples += skipped
                        next_deadline += skipped * trace.interval_ms / 1000
            finally:
                if subscription_id is not None:
                    try:
                        stop_info = self.service.stop_cyclic_trace(trace.target, subscription_id)
                        final_events = int((stop_info or {}).get("event_updates_received") or 0)
                        with trace.lock:
                            if final_events > trace.event_updates_received:
                                trace.event_updates_received = final_events
                    except Exception:
                        pass
                with trace.lock:
                    if trace.state == "running":
                        trace.state = "stopped" if trace.stop_event.is_set() else "completed"
                    trace.end_at = datetime.now(UTC)
                    footer = {
                        "kind": "footer",
                        "state": trace.state,
                        "sampling_mode": trace.sampling_mode,
                        "sample_count": trace.sample_count,
                        "dropped_samples": trace.dropped_samples,
                        "error_count": trace.error_count,
                        "event_updates_received": trace.event_updates_received,
                        "error_code": trace.error_code,
                        "ended_at": trace.end_at.isoformat(),
                    }
                try:
                    footer_line = json.dumps(footer, ensure_ascii=False, separators=(",", ":")) + "\n"
                    if stream is not None and not stream.closed:
                        stream.write(footer_line)
                        stream.flush()
                    else:
                        self._append(trace, footer)
                except OSError:
                    pass
                finally:
                    if stream is not None and not stream.closed:
                        try:
                            stream.close()
                        except OSError:
                            pass

    @classmethod
    def _summary(cls, trace: _Trace) -> dict[str, Any]:
        with trace.lock:
            end = _now() if trace.state == "running" else (
                trace.started_monotonic
                + ((trace.end_at - trace.started_at).total_seconds() if trace.end_at else 0)
            )
            elapsed_ms = max(0, int((end - trace.started_monotonic) * 1000))
            return {
                "ok": True,
                "trace_id": trace.trace_id,
                "state": trace.state,
                "target": trace.target,
                "variables": trace.variable_names,
                "requested_interval_ms": trace.interval_ms,
                "estimated_min_interval_ms": cls._estimate_min_interval_ms(
                    trace.sampling_mode, len(trace.refs)
                ),
                "sampling_mode": trace.sampling_mode,
                "requested_sampling_mode": trace.requested_sampling_mode,
                "event_updates_received": trace.event_updates_received,
                "duration_seconds": trace.duration_seconds,
                "sample_count": trace.sample_count,
                "dropped_samples": trace.dropped_samples,
                "elapsed_ms": elapsed_ms,
                "actual_interval_ms": round(trace.actual_interval_ms, 3) if trace.actual_interval_ms is not None else None,
                "last_sample": trace.last_sample,
                "error_count": trace.error_count,
                "error_code": trace.error_code,
                "trace_file": str(trace.path.resolve()),
            }

    def _get(self, trace_id: str) -> _Trace:
        if not isinstance(trace_id, str) or not trace_id.startswith("trace-"):
            raise PviTraceError("invalid trace_id", error_code="TRACE_NOT_FOUND")
        with self._lock:
            trace = self._traces.get(trace_id)
        if trace is None:
            raise PviTraceError(f"trace {trace_id!r} was not found", error_code="TRACE_NOT_FOUND")
        return trace

    def status(self, trace_id: str) -> dict[str, Any]:
        return self._summary(self._get(trace_id))

    def stop(self, trace_id: str) -> dict[str, Any]:
        trace = self._get(trace_id)
        with trace.lock:
            if trace.state == "running":
                trace.stop_event.set()
                thread = trace.thread
            else:
                thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5)
        return self._summary(trace)

    def wait(
        self,
        trace_id: str,
        *,
        poll_interval_s: float = 0.1,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        if poll_interval_s <= 0:
            raise PviTraceError("poll_interval_s must be positive", error_code="TRACE_INTERVAL_INVALID")
        trace = self._get(trace_id)
        deadline = (time.monotonic() + timeout_s) if timeout_s is not None else None
        while True:
            with trace.lock:
                state = trace.state
                thread = trace.thread
            if state != "running":
                if thread is not None and thread is not threading.current_thread():
                    thread.join(timeout=5)
                return self._summary(trace)
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        f"PVI_TRACE_WAIT_TIMEOUT: trace {trace_id!r} did not finish within {timeout_s}s"
                    )
                wait_s = min(poll_interval_s, remaining)
            else:
                wait_s = poll_interval_s
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=wait_s)
            else:
                time.sleep(wait_s)

    def read(
        self,
        trace_id: str,
        *,
        from_ms: int = 0,
        to_ms: int | None = None,
        max_samples: int = 1000,
        downsample: int = 1,
    ) -> dict[str, Any]:
        trace = self._get(trace_id)
        if from_ms < 0 or (to_ms is not None and to_ms < from_ms):
            raise PviTraceError("invalid trace time range", error_code="TRACE_RANGE_INVALID")
        if not 1 <= max_samples <= MAX_SAMPLES:
            raise PviTraceError("max_samples is out of range", error_code="TRACE_MAX_SAMPLES_INVALID")
        if downsample < 1:
            raise PviTraceError("downsample must be at least 1", error_code="TRACE_DOWNSAMPLE_INVALID")
        if not trace.path.exists():
            raise PviTraceError("trace data file is missing", error_code="TRACE_DATA_UNAVAILABLE")
        variables = trace.variable_names
        rows: list[dict[str, Any]] = []
        with trace.path.open("r", encoding="utf-8") as stream:
            for line in stream:
                try:
                    item = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise PviTraceError("trace data file is corrupt", error_code="TRACE_DATA_CORRUPT") from exc
                if item.get("kind") != "sample":
                    continue
                t_ms = int(item.get("t_ms", 0))
                if t_ms < from_ms or (to_ms is not None and t_ms > to_ms):
                    continue
                rows.append(item)
        rows = rows[::downsample]
        if len(rows) > max_samples:
            if max_samples == 1:
                rows = [rows[0]]
            else:
                indices = [round(index * (len(rows) - 1) / (max_samples - 1)) for index in range(max_samples)]
                rows = [rows[index] for index in indices]
        samples = [[item.get("t_ms"), *(item.get("values") or [])] for item in rows]
        errors = [
            {"t_ms": item.get("t_ms"), **error}
            for item in rows
            for error in (item.get("errors") or [])
        ]
        with trace.lock:
            dropped = trace.dropped_samples
        return {
            "ok": True,
            "trace_id": trace_id,
            "variables": variables,
            "samples": samples,
            "sample_count": len(samples),
            "dropped_samples": dropped,
            "errors": errors,
            "trace_file": str(trace.path.resolve()),
        }

    def close(self) -> None:
        with self._lock:
            traces = list(self._traces.values())
        for trace in traces:
            with trace.lock:
                active = trace.state == "running"
            if active:
                self.stop(trace.trace_id)
