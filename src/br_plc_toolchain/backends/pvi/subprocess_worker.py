"""Subprocess-isolated PVI worker proxy with Windows Job Object supervision."""

from __future__ import annotations

import collections
import ctypes
import json
import logging
import os
import subprocess
import sys
import threading
from concurrent.futures import Future, TimeoutError as FutureTimeoutError
from typing import Any

from .models import PviTarget
from .worker import is_pvi_transport_error
from .worker_main import decode_rpc_value, encode_rpc_value

LOG = logging.getLogger(__name__)

_ERROR_TYPES: dict[str, type[Exception]] = {
    "PermissionError": PermissionError,
    "ValueError": ValueError,
    "KeyError": KeyError,
    "TimeoutError": TimeoutError,
    "FileNotFoundError": FileNotFoundError,
    "TypeError": TypeError,
    "RuntimeError": RuntimeError,
}


if os.name == "nt":
    from ctypes import wintypes

    class _BasicLimits(ctypes.Structure):
        _fields_ = [
            ("process_time", ctypes.c_longlong),
            ("job_time", ctypes.c_longlong),
            ("flags", wintypes.DWORD),
            ("min_working_set", ctypes.c_size_t),
            ("max_working_set", ctypes.c_size_t),
            ("active_limit", wintypes.DWORD),
            ("affinity", ctypes.c_size_t),
            ("priority", wintypes.DWORD),
            ("scheduling", wintypes.DWORD),
        ]

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("basic", _BasicLimits),
            ("io_counters", ctypes.c_ulonglong * 6),
            ("memory_limits_and_peaks", ctypes.c_size_t * 4),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _create_job = _kernel32.CreateJobObjectW
    _create_job.restype = wintypes.HANDLE
    _create_job.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]

    _set_job = _kernel32.SetInformationJobObject
    _set_job.restype = wintypes.BOOL
    _set_job.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]

    _assign_job = _kernel32.AssignProcessToJobObject
    _assign_job.restype = wintypes.BOOL
    _assign_job.argtypes = [wintypes.HANDLE, wintypes.HANDLE]

    _terminate_job = _kernel32.TerminateJobObject
    _terminate_job.restype = wintypes.BOOL
    _terminate_job.argtypes = [wintypes.HANDLE, wintypes.UINT]

    _close_handle = _kernel32.CloseHandle
    _close_handle.restype = wintypes.BOOL
    _close_handle.argtypes = [wintypes.HANDLE]


class _WorkerJobObject:
    """Ensure child PVI worker processes are terminated when the parent exits."""

    def __init__(self) -> None:
        self._handle: Any = None
        if os.name != "nt":
            return
        handle = _create_job(None, None)
        if not handle:
            LOG.warning("Failed to create Windows Job Object for PVI worker (err=%s)", ctypes.get_last_error())
            return
        limits = _ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not _set_job(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            _close_handle(handle)
            LOG.warning("Failed to configure KILL_ON_JOB_CLOSE on PVI worker job (err=%s)", ctypes.get_last_error())
            return
        self._handle = handle

    def attach(self, proc: subprocess.Popen[bytes]) -> None:
        if os.name != "nt" or not self._handle:
            return
        try:
            proc_handle = int(getattr(proc, "_handle", 0))
            if proc_handle:
                if not _assign_job(self._handle, proc_handle):
                    LOG.debug(
                        "AssignProcessToJobObject failed for pid=%s (err=%s)",
                        proc.pid,
                        ctypes.get_last_error(),
                    )
        except Exception:
            LOG.debug("Could not attach PVI worker pid=%s to Job Object", proc.pid, exc_info=True)

    def terminate(self) -> None:
        if os.name == "nt" and self._handle:
            try:
                _terminate_job(self._handle, 1)
            except Exception:
                pass

    def close(self) -> None:
        if os.name == "nt" and self._handle:
            handle = self._handle
            self._handle = None
            try:
                _close_handle(handle)
            except Exception:
                pass


def _reconstruct_error(error_type: str, message: str) -> Exception:
    cls = _ERROR_TYPES.get(error_type, RuntimeError)
    if cls is KeyError:
        return KeyError(message)
    return cls(message)


class SubprocessPviWorker:
    """Drop-in subprocess-isolated replacement for PviWorker."""

    isolated_process = True

    def __init__(
        self,
        target: PviTarget,
        *,
        python_executable: str | None = None,
        worker_class: str | None = None,
    ) -> None:
        self.target = target
        self._python_executable = python_executable or sys.executable
        self._worker_class = worker_class
        self._proc: subprocess.Popen[bytes] | None = None
        self._job: _WorkerJobObject | None = None
        self._stdout_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._stderr_tail: collections.deque[str] = collections.deque(maxlen=30)
        self._write_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._pending: dict[int, Future[dict[str, Any]]] = {}
        self._next_id = 0
        self._dirty = False
        self._closed = False
        self._last_exit_code: int | None = None
        self._worker_pid: int | None = None

    @property
    def pid(self) -> int | None:
        if self._worker_pid is not None:
            return self._worker_pid
        proc = self._proc
        return proc.pid if proc is not None else None

    @property
    def last_exit_code(self) -> int | None:
        proc = self._proc
        if proc is not None:
            rc = proc.poll()
            if rc is not None:
                self._last_exit_code = rc
        return self._last_exit_code

    @property
    def running(self) -> bool:
        proc = self._proc
        return bool(proc is not None and proc.poll() is None and not self._closed)

    @property
    def dirty(self) -> bool:
        return self._dirty

    def start(self) -> None:
        if self.running:
            return
        self._closed = False
        self._dirty = False
        self._last_exit_code = None

        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        if self.target.pvi_dll_path:
            env["PVIPY_PVIDLLPATH"] = self.target.pvi_dll_path

        creationflags = 0
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        cmd = [self._python_executable, "-m", "br_plc_toolchain.backends.pvi.worker_main"]
        self._job = _WorkerJobObject()
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            creationflags=creationflags,
        )
        self._job.attach(self._proc)

        self._stdout_thread = threading.Thread(
            target=self._read_stdout,
            name=f"pvi-sub-out-{self.target.name}",
            daemon=True,
        )
        self._stderr_thread = threading.Thread(
            target=self._read_stderr,
            name=f"pvi-sub-err-{self.target.name}",
            daemon=True,
        )
        self._stdout_thread.start()
        self._stderr_thread.start()

        start_timeout = float(self.target.manager_timeout_s) + float(self.target.startup_wait_s) + 5.0
        try:
            payload: dict[str, Any] = {
                "op": "start",
                "target": encode_rpc_value(self.target),
            }
            if self._worker_class:
                payload["worker_class"] = self._worker_class
            response = self._send_request(payload, timeout_s=start_timeout)
            if not response.get("ok"):
                err_type = str(response.get("error_type") or "RuntimeError")
                err_msg = str(response.get("error") or "PVI worker subprocess failed to start")
                raise _reconstruct_error(err_type, err_msg)
            start_result = response.get("result") or {}
            if isinstance(start_result, dict) and isinstance(start_result.get("pid"), int):
                self._worker_pid = int(start_result["pid"])
            else:
                self._worker_pid = self._proc.pid
        except BaseException:
            self._force_terminate()
            raise

    def call(self, operation: str, **arguments: Any) -> Any:
        if not self.running:
            raise RuntimeError(
                f"PVI_CONNECTION_LOST: PVI worker subprocess for {self.target.name} is not running"
            )
        if self._dirty:
            raise RuntimeError("PVI_WORKER_DIRTY: the previous operation timed out or failed; reconnect is required")
        timeout_s = self._operation_timeout(operation, arguments)
        try:
            response = self._send_request(
                {
                    "op": "call",
                    "operation": operation,
                    "arguments": encode_rpc_value(arguments),
                },
                timeout_s=timeout_s,
            )
        except TimeoutError:
            self._dirty = True
            self._force_terminate()
            raise TimeoutError(
                f"PVI_OPERATION_TIMEOUT: operation {operation!r} timed out after "
                f"{timeout_s:.1f}s; subprocess terminated and target state is unknown"
            )

        if response.get("dirty"):
            self._dirty = True
        if not response.get("ok"):
            err_type = str(response.get("error_type") or "RuntimeError")
            err_msg = str(response.get("error") or f"PVI operation {operation!r} failed")
            exc = _reconstruct_error(err_type, err_msg)
            if is_pvi_transport_error(exc):
                self._dirty = True
            raise exc
        return decode_rpc_value(response.get("result"))

    def close(self) -> None:
        if self._closed and self._proc is None:
            return
        self._closed = True
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                self._send_request({"op": "close"}, timeout_s=3.0)
            except Exception:
                pass
            try:
                self._last_exit_code = proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                self._force_terminate()
        elif proc is not None:
            self._last_exit_code = proc.returncode
        self._cleanup_handles()

    def _operation_timeout(self, operation: str, arguments: dict[str, Any]) -> float:
        timeout_s = float(self.target.request_timeout_s)
        if operation == "read_many":
            refs = arguments.get("refs") or []
            link_budget = len(refs) * (self.target.variable_link_wait_s + 0.10)
            timeout_s = max(
                timeout_s,
                self.target.manager_timeout_s + self.target.startup_wait_s + link_budget + 2.0,
            )
        elif operation == "restart":
            wait_budget = float(arguments.get("wait_ready_timeout") or 30.0)
            return min(max(timeout_s, wait_budget + 15.0), 180.0)
        return min(timeout_s, 60.0)

    def _send_request(self, payload: dict[str, Any], *, timeout_s: float) -> dict[str, Any]:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.poll() is not None:
            self._dirty = True
            raise RuntimeError(
                f"PVI_CONNECTION_LOST: PVI worker subprocess for {self.target.name} is not running"
            )
        future: Future[dict[str, Any]] = Future()
        with self._pending_lock:
            self._next_id += 1
            req_id = self._next_id
            self._pending[req_id] = future

        frame = dict(payload)
        frame["id"] = req_id
        encoded = (json.dumps(frame, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        try:
            with self._write_lock:
                proc.stdin.write(encoded)
                proc.stdin.flush()
        except OSError as exc:
            with self._pending_lock:
                self._pending.pop(req_id, None)
            self._dirty = True
            raise RuntimeError(
                f"PVI_CONNECTION_LOST: failed to write to PVI worker subprocess: {exc}"
            ) from exc

        try:
            return future.result(timeout=timeout_s)
        except FutureTimeoutError as exc:
            with self._pending_lock:
                self._pending.pop(req_id, None)
            raise TimeoutError(f"PVI_OPERATION_TIMEOUT: timed out after {timeout_s:.1f}s") from exc

    def _read_stdout(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        try:
            for raw_line in proc.stdout:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    message = json.loads(line)
                except json.JSONDecodeError:
                    LOG.warning("Ignoring non-JSON line from PVI worker %s: %r", self.target.name, line[:200])
                    continue
                req_id = message.get("id")
                with self._pending_lock:
                    future = self._pending.pop(req_id, None)
                if future is not None and not future.done():
                    future.set_result(message)
        finally:
            rc = proc.poll()
            if rc is not None:
                self._last_exit_code = rc
            if not self._closed:
                self._dirty = True
            stderr_summary = " | ".join(list(self._stderr_tail)[-5:])
            detail = f" (stderr: {stderr_summary})" if stderr_summary else ""
            exc = RuntimeError(
                f"PVI_CONNECTION_LOST: PVI worker subprocess for {self.target.name} "
                f"exited unexpectedly (exit_code={rc}){detail}"
            )
            with self._pending_lock:
                pending = list(self._pending.values())
                self._pending.clear()
            for future in pending:
                if not future.done():
                    future.set_exception(exc)

    def _read_stderr(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        try:
            for raw_line in proc.stderr:
                text = raw_line.decode("utf-8", errors="replace").rstrip()
                if text:
                    self._stderr_tail.append(text)
        except Exception:
            pass

    def _force_terminate(self) -> None:
        self._closed = True
        if self._job is not None:
            self._job.terminate()
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
            try:
                self._last_exit_code = proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                pass
        elif proc is not None:
            self._last_exit_code = proc.returncode
        self._cleanup_handles()

    def _cleanup_handles(self) -> None:
        proc = self._proc
        if proc is not None:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
        if self._job is not None:
            self._job.close()
            self._job = None
        self._proc = None
        self._worker_pid = None
