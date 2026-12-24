"""Named-pipe PVI daemon server and client."""

from __future__ import annotations

import contextlib
import getpass
import hashlib
import json
import msvcrt
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from multiprocessing.connection import AuthenticationError, Client, Listener
from pathlib import Path
from typing import Any, Callable, Iterator

from br_plc_toolchain import __version__
from br_plc_toolchain.errors import PlcError

CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000
CREATE_BREAKAWAY_FROM_JOB = 0x01000000


def daemon_state_dir() -> Path:
    d = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "br-plc"
    d.mkdir(parents=True, exist_ok=True)
    return d


def pipe_address(family: int) -> str:
    user = getpass.getuser().encode("utf-8", errors="replace")
    tag = hashlib.sha1(user).hexdigest()[:8]
    return rf"\\.\pipe\br-plc-{tag}-pvi{family}"


def state_file_path(family: int, state_dir: Path | None = None) -> Path:
    return (state_dir or daemon_state_dir()) / f"daemon-pvi{family}.json"


def compute_fingerprint(pkg_dir: Path | None = None) -> str:
    base = pkg_dir or Path(__file__).resolve().parent
    h = hashlib.sha256()
    h.update(__version__.encode("utf-8"))
    for p in sorted(base.rglob("*.py")):
        try:
            st = p.stat()
        except OSError:
            continue
        rel = str(p.relative_to(base)).replace("\\", "/")
        h.update(f"{rel}:{st.st_size}:{st.st_mtime_ns}\n".encode("utf-8"))
    return h.hexdigest()[:16]


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _read_state(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _kill_pid(pid: int) -> None:
    if pid > 0:
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )


@contextlib.contextmanager
def _startup_lock(family: int, timeout: float = 15.0) -> Iterator[None]:
    lp = daemon_state_dir() / f"daemon-pvi{family}.lock"
    fh = open(lp, "a+b")
    fh.seek(0)
    if lp.stat().st_size == 0:
        fh.write(b"0")
        fh.flush()
    deadline = time.monotonic() + timeout
    locked = False
    try:
        while True:
            try:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                locked = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise PlcError("DAEMON_FAILED", f"Timed out waiting for daemon-pvi{family} startup lock")
                time.sleep(0.1)
        yield
    finally:
        if locked:
            try:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        fh.close()


class DaemonServer:
    """Named-pipe server wrapping a PviHost (or injected test host)."""

    def __init__(
        self,
        family: int,
        *,
        host_factory: Callable[[int], Any] | None = None,
        address: str | None = None,
        state_path: Path | None = None,
        idle_timeout: float | None = None,
        exit_process: bool = True,
        fingerprint: str | None = None,
    ) -> None:
        self.family = family
        self._host_factory = host_factory
        self.address = address or pipe_address(family)
        self.state_path = state_path or state_file_path(family)
        if idle_timeout is not None:
            self.idle_timeout = float(idle_timeout)
        else:
            from br_plc_toolchain.toolchain import load_daemon_config

            self.idle_timeout = float(load_daemon_config().idle_timeout)
        self.exit_process = exit_process
        self.fingerprint = fingerprint or compute_fingerprint()
        self.authkey = os.urandom(32)
        self.started = datetime.now(timezone.utc).isoformat()
        self._last_activity = time.monotonic()
        self._active_conns = 0
        self._lock = threading.Lock()
        self._stop_ev = threading.Event()
        self._damaged = False
        self._host: Any = None
        self._listener: Listener | None = None

    def _create_host(self) -> Any:
        if self._host_factory is not None:
            return self._host_factory(self.family)
        from br_plc_toolchain.pvi.host import PviHost

        return PviHost(self.family)

    def serve_forever(self) -> None:
        self._host = self._create_host()
        self._host.start()
        self._listener = Listener(self.address, family="AF_PIPE", authkey=self.authkey)
        _atomic_write_json(
            self.state_path,
            {
                "pid": os.getpid(),
                "family": self.family,
                "address": self.address,
                "authkey": self.authkey.hex(),
                "version": __version__,
                "fingerprint": self.fingerprint,
                "started": self.started,
            },
        )
        wd = threading.Thread(target=self._watchdog, daemon=True)
        wd.start()

        try:
            while not self._stop_ev.is_set():
                try:
                    conn = self._listener.accept()
                except (OSError, EOFError, AuthenticationError):
                    if self._stop_ev.is_set():
                        break
                    continue
                t = threading.Thread(target=self._handle_conn, args=(conn,), daemon=True)
                t.start()
        finally:
            self._cleanup()

    def stop(self) -> None:
        self._stop_ev.set()
        # Wake blocking accept() without auth handshake so stop() cannot block
        # forever in answer_challenge() if serve_forever() has already exited.
        try:
            c = Client(self.address, family="AF_PIPE")
            c.close()
        except Exception:
            pass

    def _watchdog(self) -> None:
        while not self._stop_ev.wait(timeout=0.5):
            with self._lock:
                idle = time.monotonic() - self._last_activity
                active = self._active_conns
            if active == 0 and idle >= self.idle_timeout:
                self.stop()
                return

    def _cleanup(self) -> None:
        if self._listener is not None:
            try:
                self._listener.close()
            except Exception:
                pass
            self._listener = None
        if self._host is not None:
            try:
                self._host.close()
            except Exception:
                pass
        try:
            self.state_path.unlink(missing_ok=True)
        except OSError:
            pass
        if self.exit_process:
            os._exit(0)

    def _send(self, conn: Any, obj: dict[str, Any]) -> bool:
        try:
            conn.send_bytes(json.dumps(obj, ensure_ascii=False).encode("utf-8"))
            return True
        except OSError:
            return False

    def _handle_conn(self, conn: Any) -> None:
        with self._lock:
            self._active_conns += 1
            self._last_activity = time.monotonic()
        shutdown_after = False
        try:
            raw = conn.recv_bytes()
            req = json.loads(raw.decode("utf-8"))
            op = str(req.get("op") or "")
            target = req.get("target")
            args = req.get("args") or {}

            if op == "ping":
                self._send(conn, {"ok": True, "data": {"pid": os.getpid(), "fingerprint": self.fingerprint}})
            elif op == "status":
                with self._lock:
                    idle_s = round(time.monotonic() - self._last_activity, 1)
                self._send(
                    conn,
                    {
                        "ok": True,
                        "data": {
                            "family": self.family,
                            "pid": os.getpid(),
                            "started": self.started,
                            "idle_s": idle_s,
                            "connected_targets": self._host.connected_targets(),
                            "active_subscriptions": self._host.active_subscriptions(),
                        },
                    },
                )
            elif op == "shutdown":
                self._send(conn, {"ok": True, "data": {"stopping": True}})
                shutdown_after = True
            elif op == "watch":
                cancel = threading.Event()

                def _emit(events: list[dict[str, Any]]) -> None:
                    if not self._send(conn, {"events": events}):
                        cancel.set()

                stats = self._host.watch(target, args, _emit, cancel_event=cancel)
                if not cancel.is_set():
                    self._send(conn, {"ok": True, "data": stats})
            else:
                timeout = min(float(req.get("timeout") or 60.0), 60.0)
                data = self._host.dispatch(op, target, args, timeout=timeout)
                self._send(conn, {"ok": True, "data": data})
        except PlcError as exc:
            self._send(conn, {"ok": False, "error": exc.to_dict()})
            if exc.code == "PVI_TIMEOUT":
                self._damaged = True
                shutdown_after = True
        except EOFError:
            pass
        except Exception as exc:
            self._send(conn, {"ok": False, "error": {"code": "DAEMON_FAILED", "message": str(exc)}})
        finally:
            try:
                conn.close()
            except Exception:
                pass
            with self._lock:
                self._active_conns -= 1
                self._last_activity = time.monotonic()
            if shutdown_after:
                self.stop()


def run_daemon_main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("pvi4", "pvi6"):
        return 2
    family = 4 if argv[0] == "pvi4" else 6
    DaemonServer(family).serve_forever()
    return 0


# --- Client API ---


def _connect_and_send(state: dict[str, Any], payload: dict[str, Any], timeout: float = 30.0) -> dict[str, Any]:
    addr = str(state["address"])
    auth = bytes.fromhex(str(state["authkey"]))
    conn = Client(addr, family="AF_PIPE", authkey=auth)
    try:
        conn.send_bytes(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        if not conn.poll(timeout):
            raise PlcError("PVI_TIMEOUT", f"Daemon request '{payload.get('op')}' timed out after {timeout}s")
        raw = conn.recv_bytes()
        return json.loads(raw.decode("utf-8"))
    finally:
        conn.close()


def _ping_state(state: dict[str, Any]) -> dict[str, Any] | None:
    try:
        res = _connect_and_send(state, {"op": "ping"}, timeout=2.0)
        return res.get("data") if res.get("ok") else None
    except Exception:
        return None


def _daemon_python_executable() -> str:
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        return str(exe)
    pythonw = exe.with_name("pythonw.exe")
    if pythonw.is_file():
        return str(pythonw)
    return str(exe)


def _hidden_startupinfo() -> Any:
    startupinfo_cls = getattr(subprocess, "STARTUPINFO", None)
    if startupinfo_cls is None:
        return None
    si = startupinfo_cls()
    si.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 0)
    si.wShowWindow = getattr(subprocess, "SW_HIDE", 0)
    return si


def _spawn_daemon(family: int) -> None:
    src_dir = Path(__file__).resolve().parent.parent
    repo_root = src_dir.parent
    log_path = daemon_state_dir() / f"daemon-pvi{family}.log"
    env = dict(os.environ)
    prev_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_dir};{prev_pp}" if prev_pp else str(src_dir)
    cmd = [_daemon_python_executable(), "-m", "br_plc_toolchain", "__daemon__", f"pvi{family}"]
    flags = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB
    fallback_flags = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    startupinfo = _hidden_startupinfo()

    with open(log_path, "ab") as log_fh:
        try:
            subprocess.Popen(
                cmd,
                cwd=str(repo_root),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log_fh,
                stderr=log_fh,
                close_fds=True,
                creationflags=flags,
                startupinfo=startupinfo,
            )
        except OSError:
            subprocess.Popen(
                cmd,
                cwd=str(repo_root),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log_fh,
                stderr=log_fh,
                close_fds=True,
                creationflags=fallback_flags,
                startupinfo=startupinfo,
            )


def ensure_daemon(family: int, *, state_dir: Path | None = None, expected_fp: str | None = None) -> dict[str, Any]:
    sp = state_file_path(family, state_dir)
    fp = expected_fp or compute_fingerprint()

    state = _read_state(sp)
    if state is not None and state.get("fingerprint") == fp:
        if _ping_state(state) is not None:
            return state

    with _startup_lock(family):
        state = _read_state(sp)
        old_pid = int(state.get("pid") or 0) if state else 0
        if state is not None:
            if state.get("fingerprint") == fp and _ping_state(state) is not None:
                return state
            # Stale or mismatched fingerprint: shut down old daemon
            try:
                _connect_and_send(state, {"op": "shutdown"}, timeout=2.0)
                time.sleep(0.3)
            except Exception:
                _kill_pid(old_pid)
            sp.unlink(missing_ok=True)

        _spawn_daemon(family)
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            cur = _read_state(sp)
            if cur is not None and int(cur.get("pid") or 0) != old_pid:
                if _ping_state(cur) is not None:
                    return cur
            time.sleep(0.15)
        raise PlcError("DAEMON_FAILED", f"Failed to start daemon-pvi{family} within 15s")


def request(
    family: int,
    op: str,
    target: dict[str, Any] | None,
    args: dict[str, Any],
    timeout: float = 30.0,
) -> Any:
    last_exc: Exception | None = None
    for attempt in range(2):
        state = ensure_daemon(family)
        try:
            res = _connect_and_send(state, {"op": op, "target": target, "args": args, "timeout": timeout}, timeout=timeout)
        except (OSError, EOFError, AuthenticationError) as exc:
            last_exc = exc
            if attempt == 0:
                continue
            raise PlcError("DAEMON_FAILED", f"Daemon communication failed: {exc}") from exc
        if res.get("ok"):
            return res.get("data")
        err = res.get("error") or {}
        raise PlcError(str(err.get("code") or "PVI_ERROR"), str(err.get("message") or "Unknown error"), hint=err.get("hint"))
    raise PlcError("DAEMON_FAILED", f"Daemon communication failed: {last_exc}")


def stream_watch(
    family: int,
    target: dict[str, Any],
    args: dict[str, Any],
    emit: Callable[[list[dict[str, Any]]], None],
) -> dict[str, Any]:
    state = ensure_daemon(family)
    conn = Client(str(state["address"]), family="AF_PIPE", authkey=bytes.fromhex(str(state["authkey"])))
    try:
        conn.send_bytes(json.dumps({"op": "watch", "target": target, "args": args}, ensure_ascii=False).encode("utf-8"))
        while True:
            msg = json.loads(conn.recv_bytes().decode("utf-8"))
            if "events" in msg:
                emit(msg["events"])
                continue
            if msg.get("ok"):
                return msg.get("data") or {}
            err = msg.get("error") or {}
            raise PlcError(str(err.get("code") or "PVI_ERROR"), str(err.get("message") or "Watch failed"))
    except KeyboardInterrupt:
        try:
            conn.close()
        except Exception:
            pass
        raise
    except (OSError, EOFError) as exc:
        raise PlcError("DAEMON_FAILED", f"Daemon watch stream interrupted: {exc}") from exc
    finally:
        try:
            conn.close()
        except Exception:
            pass


def notify_invalidate(family: int, ip: str, port: int = 11169) -> None:
    state = _read_state(state_file_path(family))
    if state is None:
        return
    try:
        _connect_and_send(state, {"op": "invalidate", "target": {"ip": ip, "port": port}, "args": {}}, timeout=3.0)
    except Exception:
        pass


def daemon_status() -> dict[str, Any]:
    daemons: list[dict[str, Any]] = []
    for fam in (4, 6):
        sp = state_file_path(fam)
        state = _read_state(sp)
        if state is None:
            continue
        try:
            res = _connect_and_send(state, {"op": "status"}, timeout=2.0)
            if res.get("ok"):
                daemons.append(res["data"])
                continue
        except Exception:
            pass
        sp.unlink(missing_ok=True)
    return {"daemons": daemons}


def daemon_stop(family: int | None = None) -> dict[str, Any]:
    fams = [family] if family in (4, 6) else [4, 6]
    stopped: list[dict[str, Any]] = []
    for fam in fams:
        sp = state_file_path(fam)
        state = _read_state(sp)
        if state is None:
            continue
        pid = int(state.get("pid") or 0)
        try:
            _connect_and_send(state, {"op": "shutdown"}, timeout=3.0)
            time.sleep(0.3)
        except Exception:
            _kill_pid(pid)
        sp.unlink(missing_ok=True)
        stopped.append({"family": fam, "pid": pid})
    return {"stopped": stopped}
