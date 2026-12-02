"""Client for lazy-starting and communicating with the local br-plc-toolchain daemon."""

from __future__ import annotations

import http.client
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from br_plc_toolchain import __version__
from br_plc_toolchain.config.loader import REPO_ROOT
from .dispatcher import code_fingerprint, load_mcp_server_modules
from .server import default_idle_timeout_seconds, default_state_dir, state_file_path


class DaemonError(RuntimeError):
    def __init__(self, message: str, *, error_code: str = "DAEMON_UNAVAILABLE") -> None:
        super().__init__(message)
        self.error_code = error_code


import threading

_INPROC_START_LOCKS_GUARD = threading.Lock()
_INPROC_START_LOCKS: dict[str, threading.RLock] = {}

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _open_process = _kernel32.OpenProcess
    _open_process.restype = wintypes.HANDLE
    _open_process.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)

    _wait_for_single_object = _kernel32.WaitForSingleObject
    _wait_for_single_object.restype = wintypes.DWORD
    _wait_for_single_object.argtypes = (wintypes.HANDLE, wintypes.DWORD)

    _close_handle = _kernel32.CloseHandle
    _close_handle.restype = wintypes.BOOL
    _close_handle.argtypes = (wintypes.HANDLE,)


def _inproc_lock_for(state_dir: Path) -> threading.RLock:
    key = os.path.normcase(os.path.abspath(str(state_dir)))
    with _INPROC_START_LOCKS_GUARD:
        lock = _INPROC_START_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _INPROC_START_LOCKS[key] = lock
        return lock


def _process_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        SYNCHRONIZE = 0x00100000
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        WAIT_TIMEOUT = 0x00000102
        handle = _open_process(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            return _wait_for_single_object(handle, 0) == WAIT_TIMEOUT
        finally:
            _close_handle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class DaemonClient:
    """Manage lazy launch, version check, and authenticated local HTTP calls to the daemon."""

    def __init__(
        self,
        *,
        state_dir: Path | None = None,
        repo_root: Path = REPO_ROOT,
        idle_timeout_seconds: float | None = None,
        startup_timeout_seconds: float = 15.0,
    ) -> None:
        self.repo_root = repo_root
        self.state_dir = (state_dir or default_state_dir(repo_root)).resolve()
        self.state_path = state_file_path(self.state_dir)
        self.log_path = self.state_dir / "daemon.log"
        self.lock_dir = self.state_dir / "locks"
        if idle_timeout_seconds is not None:
            self.idle_timeout_seconds = float(idle_timeout_seconds)
        else:
            self.idle_timeout_seconds = default_idle_timeout_seconds(repo_root)
        self.startup_timeout_seconds = startup_timeout_seconds

    def _read_state(self) -> dict[str, Any] | None:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(data, dict):
            return None
        if not data.get("host") or not data.get("port") or not data.get("token"):
            return None
        return data

    def _http_json(
        self,
        state: dict[str, Any],
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        timeout: float = 3.0,
        watch_pid: int | None = None,
    ) -> tuple[int, dict[str, Any]]:
        import select

        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        headers = {
            "Authorization": f"Bearer {state['token']}",
            "Content-Type": "application/json; charset=utf-8",
            "Connection": "close",
        }
        connect_timeout = min(float(timeout), 5.0)
        conn = http.client.HTTPConnection(str(state["host"]), int(state["port"]), timeout=connect_timeout)
        monitor_pid = (
            watch_pid
            if (watch_pid is not None and watch_pid > 0 and watch_pid != os.getpid())
            else None
        )
        deadline = time.monotonic() + float(timeout)

        try:
            conn.request(method, path, body=data, headers=headers)
            sock = getattr(conn, "sock", None)
            if sock is not None and monitor_pid is not None:
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError(f"Daemon HTTP request timed out after {timeout}s.")
                    ready, _, _ = select.select([sock], [], [], min(0.5, remaining))
                    if ready:
                        break
                    if not _process_alive(monitor_pid):
                        raise DaemonError(
                            f"Local daemon process (pid={monitor_pid}) exited unexpectedly while handling {method} {path}.",
                            error_code="DAEMON_UNAVAILABLE",
                        )
            if sock is not None:
                sock.settimeout(max(1.0, deadline - time.monotonic()))
            resp = conn.getresponse()
            status = int(resp.status)
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw) if raw else {}
            except json.JSONDecodeError as exc:
                if status >= 400:
                    return status, {"ok": False, "error": raw or f"HTTP {status}"}
                raise DaemonError(f"Daemon returned invalid JSON: {exc}", error_code="DAEMON_UNAVAILABLE") from exc
            return status, parsed
        except DaemonError:
            raise
        except (http.client.HTTPException, TimeoutError, OSError) as exc:
            if monitor_pid is not None and not _process_alive(monitor_pid):
                raise DaemonError(
                    f"Local daemon process (pid={monitor_pid}) exited unexpectedly while handling {method} {path}.",
                    error_code="DAEMON_UNAVAILABLE",
                ) from exc
            raise DaemonError(f"Daemon HTTP request failed: {exc}", error_code="DAEMON_UNAVAILABLE") from exc
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _probe(self, state: dict[str, Any], *, timeout: float = 1.5) -> dict[str, Any] | None:
        try:
            code, payload = self._http_json(state, "GET", "/v1/status", timeout=timeout)
        except DaemonError:
            return None
        if code == 200 and payload.get("ok"):
            return payload
        return None

    def status(self) -> dict[str, Any]:
        expected_fp = code_fingerprint(self.repo_root)
        state = self._read_state()
        if state is None:
            return {
                "ok": True,
                "running": False,
                "state_file": str(self.state_path),
                "expected_version": __version__,
                "expected_code_fingerprint": expected_fp,
            }
        live = self._probe(state)
        if live is None:
            pid = int(state.get("pid") or 0)
            alive = _process_alive(pid)
            return {
                "ok": True,
                "running": False,
                "stale_state_file": True,
                "stale_pid": pid,
                "stale_pid_alive": alive,
                "state_file": str(self.state_path),
                "expected_version": __version__,
                "expected_code_fingerprint": expected_fp,
            }
        live["code_current"] = (
            live.get("version") == __version__
            and live.get("code_fingerprint") == expected_fp
        )
        live["expected_version"] = __version__
        live["expected_code_fingerprint"] = expected_fp
        return live

    def _stop_instance(self, state: dict[str, Any], *, wait_seconds: float = 5.0) -> dict[str, Any]:
        pid = int(state.get("pid") or 0)
        try:
            self._http_json(state, "POST", "/v1/shutdown", body={}, timeout=2.0)
        except DaemonError:
            pass
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            if pid > 0:
                if not _process_alive(pid):
                    break
            elif self._probe(state, timeout=0.3) is None:
                break
            time.sleep(0.1)
        if pid > 0 and not _process_alive(pid):
            try:
                current = self._read_state()
                if current and current.get("token") == state.get("token"):
                    self.state_path.unlink(missing_ok=True)
            except OSError:
                pass
        return {"ok": True, "stopped": True, "pid": pid}

    def stop(self) -> dict[str, Any]:
        state = self._read_state()
        if state is None:
            return {"ok": True, "stopped": False, "already_stopped": True}
        live = self._probe(state)
        if live is None:
            pid = int(state.get("pid") or 0)
            if pid <= 0 or not _process_alive(pid):
                try:
                    self.state_path.unlink(missing_ok=True)
                except OSError:
                    pass
                return {"ok": True, "stopped": False, "already_stopped": True, "cleaned_stale_state": True}
        return self._stop_instance(state)

    def _spawn_detached(self) -> subprocess.Popen[Any]:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        src_dir = str(self.repo_root / "src")
        existing_pypath = env.get("PYTHONPATH", "")
        if src_dir not in existing_pypath.split(os.pathsep):
            env["PYTHONPATH"] = f"{src_dir}{os.pathsep}{existing_pypath}" if existing_pypath else src_dir
        env["BR_PLC_DAEMON_DIR"] = str(self.state_dir)
        env["BR_PLC_DAEMON_IDLE_SECONDS"] = str(self.idle_timeout_seconds)

        cmd = [
            sys.executable,
            "-m",
            "br_plc_toolchain.daemon",
            "--state-dir",
            str(self.state_dir),
            "--idle-timeout",
            str(self.idle_timeout_seconds),
        ]
        log_handle = self.log_path.open("a", encoding="utf-8")
        try:
            kwargs: dict[str, Any] = {
                "cwd": str(self.repo_root),
                "env": env,
                "stdin": subprocess.DEVNULL,
                "stdout": log_handle,
                "stderr": log_handle,
                "close_fds": True,
            }
            if os.name == "nt":
                detached = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
                new_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
                no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
                base_flags = detached | new_group | no_window
                try:
                    return subprocess.Popen(cmd, creationflags=base_flags | breakaway, **kwargs)
                except OSError:
                    return subprocess.Popen(cmd, creationflags=base_flags, **kwargs)
            else:
                kwargs["start_new_session"] = True
                return subprocess.Popen(cmd, **kwargs)
        finally:
            log_handle.close()

    def _acquire_startup_lock(self):
        _, _, _, _, locks, _ = load_mcp_server_modules()
        deadline = time.monotonic() + self.startup_timeout_seconds
        while True:
            try:
                return locks.acquire_lock(
                    f"cli:daemon:start:{self.state_dir}",
                    directory=self.lock_dir,
                    metadata={"purpose": "daemon_startup", "state_dir": str(self.state_dir)},
                    stale_after_seconds=60,
                )
            except locks.LockConflict:
                if time.monotonic() >= deadline:
                    raise DaemonError(
                        "Timed out waiting for daemon startup lock.",
                        error_code="DAEMON_START_FAILED",
                    )
                time.sleep(0.1)

    @staticmethod
    def _daemon_is_busy(live: dict[str, Any]) -> bool:
        return (
            int(live.get("active_requests") or 0) > 0
            or int(live.get("active_downloads") or 0) > 0
            or int(live.get("active_traces") or 0) > 0
        )

    def ensure_running(
        self, *, auto_restart_on_code_change: bool = True
    ) -> tuple[dict[str, Any], list[str]]:
        expected_fp = code_fingerprint(self.repo_root)
        warnings: list[str] = []

        # Fast path without lock
        state = self._read_state()
        if state is not None:
            live = self._probe(state)
            if live is not None:
                matches = (
                    live.get("version") == __version__
                    and live.get("code_fingerprint") == expected_fp
                )
                if matches or not auto_restart_on_code_change:
                    return state, warnings
                if self._daemon_is_busy(live):
                    warnings.append(
                        "Daemon code version changed, but auto-restart was deferred because active requests, downloads, or traces are running."
                    )
                    return state, warnings

        with _inproc_lock_for(self.state_dir):
            lock = self._acquire_startup_lock()
            try:
                # Double-check after acquiring startup lock
                state = self._read_state()
                if state is not None:
                    live = self._probe(state)
                    if live is not None:
                        matches = (
                            live.get("version") == __version__
                            and live.get("code_fingerprint") == expected_fp
                        )
                        if matches or not auto_restart_on_code_change:
                            return state, warnings
                        if self._daemon_is_busy(live):
                            warnings.append(
                                "Daemon code version changed, but auto-restart was deferred because active requests, downloads, or traces are running."
                            )
                            return state, warnings
                        self._stop_instance(state)
                    else:
                        # Stale state file
                        try:
                            self.state_path.unlink(missing_ok=True)
                        except OSError:
                            pass

                previous_token = state.get("token") if state else None
                proc = self._spawn_detached()
                deadline = time.monotonic() + self.startup_timeout_seconds
                while time.monotonic() < deadline:
                    new_state = self._read_state()
                    if new_state is not None and new_state.get("token") != previous_token:
                        live = self._probe(new_state, timeout=1.0)
                        if live is not None:
                            return new_state, warnings
                    if proc.poll() is not None:
                        raise DaemonError(
                            f"Daemon process exited prematurely with code {proc.returncode}. See {self.log_path}.",
                            error_code="DAEMON_START_FAILED",
                        )
                    time.sleep(0.1)

                raise DaemonError(
                    f"Timed out waiting for local daemon to start ({self.startup_timeout_seconds}s). See {self.log_path}.",
                    error_code="DAEMON_START_FAILED",
                )
            finally:
                lock.release()

    def restart(self) -> dict[str, Any]:
        self.stop()
        state, warnings = self.ensure_running(auto_restart_on_code_change=False)
        status = self.status()
        status["restarted"] = True
        if warnings:
            status["warnings"] = warnings
        status.setdefault("pid", state.get("pid"))
        status.setdefault("port", state.get("port"))
        return status

    def invoke(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        async_download: bool = False,
        http_timeout: float | None = None,
    ) -> dict[str, Any]:
        state, warnings = self.ensure_running()
        if http_timeout is None:
            arg_timeout = arguments.get("timeout_seconds")
            if isinstance(arg_timeout, (int, float)) and arg_timeout > 0:
                http_timeout = max(120.0, float(arg_timeout) + 60.0)
            elif tool_name in {"plc_build_project", "plc_provision_arsim", "plc_add_project_library"}:
                http_timeout = 660.0
            else:
                http_timeout = 180.0

        daemon_pid = int(state.get("pid") or 0) or None
        code, payload = self._http_json(
            state,
            "POST",
            "/v1/invoke",
            body={
                "tool": tool_name,
                "arguments": arguments,
                "async_download": async_download,
            },
            timeout=http_timeout,
            watch_pid=daemon_pid,
        )
        if code == 401:
            raise DaemonError("Daemon rejected authorization token.", error_code="DAEMON_UNAVAILABLE")
        if warnings:
            existing = payload.get("warnings")
            if isinstance(existing, list):
                payload["warnings"] = [*existing, *warnings]
            else:
                payload["warnings"] = warnings
        return payload
