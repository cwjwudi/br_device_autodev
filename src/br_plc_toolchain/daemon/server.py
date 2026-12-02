"""Local HTTP daemon bound to 127.0.0.1 with bearer token auth and idle auto-exit."""

from __future__ import annotations

import argparse
import hmac
import json
import os
import secrets
import signal
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from br_plc_toolchain import __version__
from br_plc_toolchain.config.loader import REPO_ROOT
from .dispatcher import code_fingerprint, dispatch_tool, load_mcp_server_modules
from .session_pool import DaemonSessionPool


DEFAULT_IDLE_TIMEOUT_SECONDS = 900.0
MAX_CONCURRENT_DOWNLOADS = 8


def default_idle_timeout_seconds(repo_root: Path = REPO_ROOT) -> float:
    env_idle = os.environ.get("BR_PLC_DAEMON_IDLE_SECONDS")
    if env_idle:
        try:
            return max(0.5, float(env_idle))
        except ValueError:
            pass
    base_path = repo_root / "config" / "defaults" / "base.json"
    try:
        data = json.loads(base_path.read_text(encoding="utf-8-sig"))
        value = (data.get("daemon") or {}).get("idle_timeout_seconds")
        if value is not None:
            return max(0.5, float(value))
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        pass
    return DEFAULT_IDLE_TIMEOUT_SECONDS


def default_state_dir(repo_root: Path = REPO_ROOT) -> Path:
    override = os.environ.get("BR_PLC_DAEMON_DIR")
    if override:
        return Path(override).resolve()
    return (repo_root / "var" / "daemon").resolve()


def state_file_path(state_dir: Path | None = None) -> Path:
    return (state_dir or default_state_dir()) / "daemon.json"


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


class LocalDaemonServer:
    """Lazy local daemon reusing PVI sessions and async trace/download state."""

    def __init__(
        self,
        *,
        state_dir: Path | None = None,
        idle_timeout_seconds: float = DEFAULT_IDLE_TIMEOUT_SECONDS,
        repo_root: Path = REPO_ROOT,
        session_pool: DaemonSessionPool | None = None,
        token: str | None = None,
    ) -> None:
        self.repo_root = repo_root
        self.state_dir = (state_dir or default_state_dir(repo_root)).resolve()
        self.state_path = state_file_path(self.state_dir)
        self.idle_timeout_seconds = max(0.5, float(idle_timeout_seconds))
        self.token = token or secrets.token_urlsafe(32)
        self.version = __version__
        self.fingerprint = code_fingerprint(repo_root)
        self.started_at = datetime.now(UTC).isoformat()
        self.started_monotonic = time.monotonic()

        self.session_pool = session_pool or DaemonSessionPool(repo_root=repo_root)
        self._lock = threading.RLock()
        self._active_requests = 0
        self._active_downloads = 0
        self._last_activity = time.monotonic()
        self._shutdown_requested = threading.Event()
        self._download_slots = threading.BoundedSemaphore(MAX_CONCURRENT_DOWNLOADS)
        self._download_executor = ThreadPoolExecutor(
            max_workers=MAX_CONCURRENT_DOWNLOADS,
            thread_name_prefix="cli-daemon-dl",
        )
        self._httpd: ThreadingHTTPServer | None = None
        self._watchdog_thread: threading.Thread | None = None
        self._closed = False

    @property
    def host(self) -> str:
        return "127.0.0.1"

    @property
    def port(self) -> int:
        if self._httpd is None:
            return 0
        return int(self._httpd.server_address[1])

    def _touch(self) -> None:
        with self._lock:
            self._last_activity = time.monotonic()

    def _verify_token(self, header: str | None) -> bool:
        if not header or not header.startswith("Bearer "):
            return False
        presented = header[len("Bearer ") :].strip()
        if not presented:
            return False
        return hmac.compare_digest(presented, self.token)

    def status_payload(self) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            active_requests = self._active_requests
            active_downloads = self._active_downloads
            idle_seconds = round(max(0.0, now - self._last_activity), 3)
        pool_summary = self.session_pool.summary()
        return {
            "ok": True,
            "running": True,
            "pid": os.getpid(),
            "host": self.host,
            "port": self.port,
            "version": self.version,
            "code_fingerprint": self.fingerprint,
            "started_at": self.started_at,
            "uptime_seconds": round(max(0.0, now - self.started_monotonic), 3),
            "idle_seconds": idle_seconds,
            "idle_timeout_seconds": self.idle_timeout_seconds,
            "idle_remaining_seconds": round(max(0.0, self.idle_timeout_seconds - idle_seconds), 3),
            "active_requests": active_requests,
            "active_downloads": active_downloads,
            "active_traces": pool_summary["active_traces"],
            "sessions": pool_summary["sessions"],
            "session_count": pool_summary["session_count"],
            "state_file": str(self.state_path),
            "repo_root": str(self.repo_root),
        }

    def _submit_async_download(self, arguments: dict[str, Any]) -> dict[str, Any]:
        server, _toolchain, _download, download_recovery, _locks, schemas = load_mcp_server_modules()
        from validation import validate_json_schema  # type: ignore[import-not-found]

        definition = server.TOOL_DEFINITIONS_BY_NAME["plc_download_ruc"]
        validation_errors = validate_json_schema(arguments, definition["inputSchema"])
        has_target = any(
            isinstance(arguments.get(key), str) and bool(arguments[key].strip())
            for key in ("target", "environment")
        )
        if not has_target:
            validation_errors.append(
                {
                    "path": "$.target",
                    "keyword": "explicitTarget",
                    "message": "Target-changing tools require an explicit non-empty target or environment.",
                }
            )
        if validation_errors:
            return dispatch_tool("plc_download_ruc", arguments, session_pool=self.session_pool)

        if arguments.get("execute") is not True:
            return dispatch_tool("plc_download_ruc", arguments, session_pool=self.session_pool)

        operation_id = uuid.uuid4().hex
        request_id = str(arguments.get("request_id") or operation_id)
        if not download_recovery.valid_request_id(request_id):
            return dispatch_tool("plc_download_ruc", arguments, session_pool=self.session_pool)

        if not self._download_slots.acquire(blocking=False):
            return dispatch_tool(
                "plc_download_ruc",
                {**arguments, "request_id": request_id},
                session_pool=self.session_pool,
                operation_id=operation_id,
                download_busy=True,
            )

        with self._lock:
            self._active_downloads += 1

        def _worker() -> None:
            try:
                dispatch_tool(
                    "plc_download_ruc",
                    {**arguments, "request_id": request_id},
                    session_pool=self.session_pool,
                    operation_id=operation_id,
                    download_busy=False,
                )
            finally:
                with self._lock:
                    self._active_downloads = max(0, self._active_downloads - 1)
                    self._last_activity = time.monotonic()
                self._download_slots.release()

        self._download_executor.submit(_worker)
        return {
            "ok": True,
            "accepted": True,
            "async": True,
            "tool": "plc_download_ruc",
            "request_id": request_id,
            "attempt_id": operation_id,
            "download_state": "in_progress",
            "next_actions": [
                f"Query download status with: plc-cli download result --request-id {request_id} --json"
            ],
        }

    def invoke(self, tool_name: str, arguments: dict[str, Any], *, async_download: bool = False) -> dict[str, Any]:
        self._touch()
        with self._lock:
            self._active_requests += 1
        try:
            if tool_name == "plc_download_ruc" and async_download:
                return self._submit_async_download(arguments)
            if tool_name == "plc_download_ruc":
                if not self._download_slots.acquire(blocking=False):
                    return dispatch_tool(
                        tool_name,
                        arguments,
                        session_pool=self.session_pool,
                        download_busy=True,
                    )
                with self._lock:
                    self._active_downloads += 1
                try:
                    return dispatch_tool(
                        tool_name,
                        arguments,
                        session_pool=self.session_pool,
                        download_busy=False,
                    )
                finally:
                    with self._lock:
                        self._active_downloads = max(0, self._active_downloads - 1)
                    self._download_slots.release()
            return dispatch_tool(tool_name, arguments, session_pool=self.session_pool)
        finally:
            with self._lock:
                self._active_requests = max(0, self._active_requests - 1)
                self._last_activity = time.monotonic()

    def request_shutdown(self) -> None:
        self._shutdown_requested.set()
        httpd = self._httpd
        if httpd is not None:
            threading.Thread(target=httpd.shutdown, daemon=True, name="cli-daemon-shutdown").start()

    def _idle_watchdog(self) -> None:
        poll = min(5.0, max(0.1, self.idle_timeout_seconds / 4.0))
        while not self._shutdown_requested.wait(poll):
            with self._lock:
                idle_for = time.monotonic() - self._last_activity
                busy = self._active_requests > 0 or self._active_downloads > 0
            if busy:
                continue
            if self.session_pool.active_trace_count() > 0:
                self._touch()
                continue
            if idle_for >= self.idle_timeout_seconds:
                self.request_shutdown()
                return

    def _build_handler_class(self):
        daemon = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_json(self, status: int, payload: dict[str, Any]) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)

            def _require_auth(self) -> bool:
                if daemon._verify_token(self.headers.get("Authorization")):
                    return True
                self._send_json(
                    HTTPStatus.UNAUTHORIZED,
                    {
                        "ok": False,
                        "error_code": "UNAUTHORIZED",
                        "error": "Missing or invalid daemon bearer token.",
                    },
                )
                return False

            def do_GET(self) -> None:  # noqa: N802
                if not self._require_auth():
                    return
                if self.path == "/v1/status":
                    self._send_json(HTTPStatus.OK, daemon.status_payload())
                    return
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"ok": False, "error_code": "NOT_FOUND", "error": f"Unknown endpoint: {self.path}"},
                )

            def do_POST(self) -> None:  # noqa: N802
                if not self._require_auth():
                    return
                if self.path == "/v1/shutdown":
                    self._send_json(HTTPStatus.OK, {"ok": True, "stopping": True, "pid": os.getpid()})
                    daemon.request_shutdown()
                    return
                if self.path != "/v1/invoke":
                    self._send_json(
                        HTTPStatus.NOT_FOUND,
                        {"ok": False, "error_code": "NOT_FOUND", "error": f"Unknown endpoint: {self.path}"},
                    )
                    return

                length_raw = self.headers.get("Content-Length", "0")
                try:
                    length = int(length_raw)
                except ValueError:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"ok": False, "error_code": "CONFIGURATION_ERROR", "error": "Invalid Content-Length."},
                    )
                    return
                raw = self.rfile.read(max(0, length))
                try:
                    body = json.loads(raw.decode("utf-8")) if raw else {}
                except json.JSONDecodeError as exc:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"ok": False, "error_code": "CONFIGURATION_ERROR", "error": f"Invalid JSON body: {exc}"},
                    )
                    return

                tool_name = body.get("tool")
                arguments = body.get("arguments")
                async_download = bool(body.get("async_download", False))
                if not isinstance(tool_name, str) or not tool_name:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"ok": False, "error_code": "CONFIGURATION_ERROR", "error": "Field 'tool' must be a non-empty string."},
                    )
                    return
                if arguments is None:
                    arguments = {}
                if not isinstance(arguments, dict):
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"ok": False, "error_code": "CONFIGURATION_ERROR", "error": "Field 'arguments' must be an object."},
                    )
                    return

                try:
                    payload = daemon.invoke(tool_name, arguments, async_download=async_download)
                    self._send_json(HTTPStatus.OK, payload)
                except Exception as exc:
                    self._send_json(
                        HTTPStatus.INTERNAL_SERVER_ERROR,
                        {
                            "ok": False,
                            "tool": tool_name,
                            "error_code": "INTERNAL_ERROR",
                            "error": str(exc),
                        },
                    )

        return _Handler

    def _write_state_file(self) -> None:
        payload = {
            "pid": os.getpid(),
            "host": self.host,
            "port": self.port,
            "token": self.token,
            "version": self.version,
            "code_fingerprint": self.fingerprint,
            "started_at": self.started_at,
            "idle_timeout_seconds": self.idle_timeout_seconds,
            "repo_root": str(self.repo_root),
        }
        _atomic_write_json(self.state_path, payload)

    def _remove_own_state_file(self) -> None:
        try:
            current = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if current.get("pid") == os.getpid() and current.get("token") == self.token:
            try:
                self.state_path.unlink(missing_ok=True)
            except OSError:
                pass

    def start(self) -> None:
        """Bind server, write state file, and start watchdog without blocking."""
        _, toolchain, *_ = load_mcp_server_modules()
        toolchain.start_catalog_watcher()
        self._httpd = ThreadingHTTPServer((self.host, 0), self._build_handler_class())
        self._httpd.daemon_threads = True
        self._write_state_file()
        self._watchdog_thread = threading.Thread(
            target=self._idle_watchdog,
            daemon=True,
            name="cli-daemon-watchdog",
        )
        self._watchdog_thread.start()

    def serve_forever(self) -> None:
        if self._httpd is None:
            self.start()
        assert self._httpd is not None
        try:
            self._httpd.serve_forever(poll_interval=0.25)
        finally:
            self.close()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._shutdown_requested.set()
        if self._httpd is not None:
            try:
                self._httpd.server_close()
            except Exception:
                pass
        self._download_executor.shutdown(wait=True, cancel_futures=False)
        self.session_pool.close_all()
        try:
            _, toolchain, *_ = load_mcp_server_modules()
            toolchain.close_catalog_watcher()
            toolchain.close_runtime_pvi_service()
        except Exception:
            pass
        self._remove_own_state_file()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="br-plc-toolchain lazy local daemon")
    parser.add_argument(
        "--state-dir",
        default=None,
        help="Override daemon state directory (default: var/daemon or BR_PLC_DAEMON_DIR).",
    )
    parser.add_argument(
        "--idle-timeout",
        type=float,
        default=None,
        help="Idle auto-exit timeout in seconds (default: 900 or BR_PLC_DAEMON_IDLE_SECONDS).",
    )
    args = parser.parse_args(argv)

    idle_timeout = (
        args.idle_timeout
        if args.idle_timeout is not None
        else default_idle_timeout_seconds()
    )
    state_dir = Path(args.state_dir).resolve() if args.state_dir else default_state_dir()

    daemon = LocalDaemonServer(state_dir=state_dir, idle_timeout_seconds=idle_timeout)

    def _handle_signal(_signum: int, _frame: Any) -> None:
        daemon.request_shutdown()

    for sig_name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _handle_signal)
            except (OSError, ValueError):
                pass

    daemon.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
