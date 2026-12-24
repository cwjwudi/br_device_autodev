"""Single-threaded PVI host: connection management, caching, read/write, restart, and watch."""

from __future__ import annotations

import concurrent.futures
import ctypes
import fnmatch
import os
import queue
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from br_plc_toolchain import pvitransfer
from br_plc_toolchain.errors import PlcError
from br_plc_toolchain.pvi import dll as pvidll
from br_plc_toolchain.pvi.types import (
    TypeInfo,
    decode_value,
    encode_value,
    expand_leaves,
    parse_cli_value,
    parse_type_string,
)
from br_plc_toolchain.toolchain import discover_toolchain

# A read batch fails only after this long without any response arriving.
BATCH_IDLE_TIMEOUT_S = 10.0

# Upper bound of samples handed to one watch emit() call.
MAX_EMIT_BATCH = 1000

_KV_RE = re.compile(r'(\w+)=("[^"]*"|\S*)')


def _map_run_state(st: str) -> str:
    s = st.strip()
    if s in ("WarmStart", "ColdStart"):
        return "RUN"
    if s == "Diagnose":
        return "DIAG"
    if s in ("Error", "Reset"):
        return "SERV"
    return "UNKNOWN"


def _split_var_name(full_name: str) -> tuple[str | None, str]:
    if ":" in full_name:
        task, var = full_name.split(":", 1)
        return task.strip(), var.strip()
    return None, full_name.strip()


@dataclass
class _VarEntry:
    link_id: int
    type_info: TypeInfo


@dataclass
class _CpuSession:
    ip: str
    port: int
    name: str
    link_id: int
    connected: bool = False
    last_err: int = 0
    tasks: dict[str, tuple[str, int]] = field(default_factory=dict)  # task_name -> (obj_name, link_id)
    vars: dict[str, _VarEntry] = field(default_factory=dict)


@dataclass
class _SubBinding:
    var_name: str
    type_info: TypeInfo
    out_q: queue.Queue[dict[str, Any]]
    t0: float


class PviHost:
    """Owns a single PVI client handle on a dedicated thread."""

    def __init__(self, pvi_family: int = 6) -> None:
        self.pvi_family = pvi_family
        self._dll: ctypes.WinDLL | None = None
        self._pvi_bin: Path | None = None
        self._h_pvi = pvidll.DWORD(0)
        self._line_id = 0
        self._dev_id = 0
        self._seq = 0
        self._arranged = False
        self._cpus: dict[tuple[str, int], _CpuSession] = {}
        self._cpu_by_link: dict[int, _CpuSession] = {}
        self._subs: dict[int, _SubBinding] = {}
        self._cpu_sub_queues: dict[int, set[queue.Queue[dict[str, Any]]]] = {}
        # Outstanding PviXReadRequest tokens (the response's lParam) -> result dict of their batch
        self._pending_reads: dict[int, dict[int, tuple[int, bytes]]] = {}
        self._read_token = 0

        self._cmd_q: queue.Queue[tuple[Callable[[], Any], concurrent.futures.Future[Any]] | None] = queue.Queue()
        self._k32 = ctypes.windll.kernel32
        self._event = self._k32.CreateEventW(None, False, False, None)
        self._stop = False
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._init_error: Exception | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name=f"pvi{self.pvi_family}-host", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=15.0)
        if self._init_error is not None:
            raise self._init_error

    def close(self) -> None:
        if self._thread is None:
            return
        self._stop = True
        self._cmd_q.put(None)
        self._k32.SetEvent(self._event)
        self._thread.join(timeout=5.0)
        self._thread = None
        if self._event:
            self._k32.CloseHandle(self._event)
            self._event = None

    def call(self, fn: Callable[[], Any], timeout: float = 60.0) -> Any:
        if self._thread is None:
            self.start()
        fut: concurrent.futures.Future[Any] = concurrent.futures.Future()
        self._cmd_q.put((fn, fut))
        self._k32.SetEvent(self._event)
        try:
            return fut.result(timeout=timeout)
        except concurrent.futures.TimeoutError as exc:
            raise PlcError("PVI_TIMEOUT", f"PVI operation timed out after {timeout}s") from exc

    def connected_targets(self) -> list[str]:
        return [f"{ip}:{port}" for (ip, port), c in self._cpus.items() if c.connected]

    def active_subscriptions(self) -> int:
        return len(self._subs)

    # --- PVI thread internals ---

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def _init_pvi(self) -> None:
        tc = discover_toolchain(self.pvi_family)
        if not tc.pvi_bin or not tc.pvi_dll:
            raise PlcError("TOOLCHAIN_NOT_FOUND", f"PVI{self.pvi_family} DLL not found")
        self._pvi_bin = Path(tc.pvi_bin)
        self._dll = pvidll.load_pvi_dll(tc.pvi_bin, tc.pvi_dll)

        rc = self._dll.PviXInitialize(ctypes.byref(self._h_pvi), 5, 0, b"", None)
        if rc == 12050:
            man = self._pvi_bin / ("Pvi6Man.exe" if self.pvi_family == 6 else "PviMan.exe")
            if man.is_file():
                subprocess.Popen(
                    [str(man)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=0x08000000 | 0x00000200,
                )
                time.sleep(3.0)
                rc = self._dll.PviXInitialize(ctypes.byref(self._h_pvi), 5, 0, b"", None)
        if rc != 0:
            raise pvidll.pvi_error(rc, "PviXInitialize")

        for ev in (pvidll.POBJ_EVENT_PVI_CONNECT, pvidll.POBJ_EVENT_PVI_DISCONN, pvidll.POBJ_EVENT_PVI_ARRANGE):
            self._dll.PviXSetGlobEventMsg(self._h_pvi, ev, pvidll.PVI_HMSG_NIL, pvidll.SET_PVIFUNCTION, 0)

        deadline = time.monotonic() + 5.0
        while not self._arranged and time.monotonic() < deadline:
            if self._drain_events() == 0:
                self._k32.WaitForSingleObject(self._event, 50)
        self._ensure_line_device()

    def _create_obj(self, name: str, otype: int, desc: str, ldesc: str) -> int:
        assert self._dll is not None
        lid = pvidll.DWORD(0)
        rc = self._dll.PviXCreate(
            self._h_pvi,
            ctypes.byref(lid),
            name.encode("mbcs"),
            otype,
            desc.encode("mbcs"),
            pvidll.PVI_HMSG_NIL,
            pvidll.SET_PVIFUNCTION,
            0,
            ldesc.encode("mbcs"),
        )
        if rc != 0:
            raise pvidll.pvi_error(rc, f"PviXCreate({name})")
        return lid.value

    def _unlink(self, lid: int) -> None:
        if lid and self._dll is not None:
            self._dll.PviXUnlink(self._h_pvi, lid)

    def _ensure_line_device(self) -> None:
        if not self._line_id:
            self._line_id = self._create_obj("@Pvi/LNANSL", pvidll.POBJ_LINE, "CD=LNANSL", "EV=e")
        if not self._dev_id:
            self._dev_id = self._create_obj("@Pvi/LNANSL/TCP", pvidll.POBJ_DEVICE, 'CD="/IF=TcpIp"', "EV=e")

    def _drop_all_objects(self, notify_error: bool) -> None:
        if notify_error:
            for qset in self._cpu_sub_queues.values():
                for q in list(qset):
                    q.put({"event": "error", "code": "PVI_UNREACHABLE", "message": "PVI Manager disconnected"})
        for token, results in self._pending_reads.items():
            results[token] = (12040, b"")
        self._pending_reads.clear()
        self._subs.clear()
        self._cpu_sub_queues.clear()
        self._cpus.clear()
        self._cpu_by_link.clear()
        self._line_id = 0
        self._dev_id = 0

    def _drain_events(self, max_count: int = 512) -> int:
        assert self._dll is not None
        processed = 0
        while processed < max_count:
            w = pvidll.WPARAM(0)
            lp = pvidll.LPARAM(0)
            hm = pvidll.LPVOID(0)
            rc = self._dll.PviXGetNextResponse(
                self._h_pvi, ctypes.byref(w), ctypes.byref(lp), ctypes.byref(hm), self._event
            )
            if rc != 0 or w.value == 0:
                break
            processed += 1
            dlen = pvidll.DWORD(0)
            info = pvidll.T_RESPONSE_INFO()
            self._dll.PviXGetResponseInfo(
                self._h_pvi, w, None, ctypes.byref(dlen), ctypes.byref(info), ctypes.sizeof(info)
            )
            if lp.value:
                # Read response. Its nType equals POBJ_EVENT_DATA, so only the token tells it from an event.
                buf = ctypes.create_string_buffer(max(dlen.value, 1))
                rc = self._dll.PviXReadResponse(self._h_pvi, w, buf, dlen.value)
                results = self._pending_reads.pop(lp.value, None)
                if results is not None:  # None: late response of a timed-out batch
                    results[lp.value] = (info.ErrCode or rc, buf.raw[: dlen.value])
                continue

            raw_data: bytes | None = None
            if info.nType == pvidll.POBJ_EVENT_DATA and info.LinkID in self._subs and dlen.value > 0:
                buf = ctypes.create_string_buffer(dlen.value)
                self._dll.PviXReadResponse(self._h_pvi, w, buf, dlen.value)
                raw_data = buf.raw
            else:
                self._dll.PviXReadResponse(self._h_pvi, w, None, 0)

            self._handle_event(info, raw_data)
        return processed

    def _handle_event(self, info: pvidll.T_RESPONSE_INFO, raw_data: bytes | None) -> None:
        nt = info.nType
        lid = info.LinkID
        if nt == pvidll.POBJ_EVENT_PVI_ARRANGE:
            self._arranged = True
            self._ensure_line_device()
            return
        if nt == pvidll.POBJ_EVENT_PVI_DISCONN:
            self._arranged = False
            self._drop_all_objects(notify_error=True)
            return
        if nt == pvidll.POBJ_EVENT_ERROR:
            cpu = self._cpu_by_link.get(lid)
            if cpu is not None:
                cpu.last_err = info.ErrCode
                if info.ErrCode == 0:
                    cpu.connected = True
                else:
                    cpu.connected = False
                    for q in list(self._cpu_sub_queues.get(lid, ())):
                        q.put({"event": "error", "code": "PVI_UNREACHABLE", "message": pvidll.pvi_error(info.ErrCode).message})
            sub = self._subs.get(lid)
            if sub is not None and info.ErrCode != 0:
                err = pvidll.pvi_error(info.ErrCode, f"Subscribe {sub.var_name}")
                sub.out_q.put({"event": "error", "var": sub.var_name, "code": err.code, "message": err.message})
            return
        if nt == pvidll.POBJ_EVENT_DATA and raw_data is not None:
            sub = self._subs.get(lid)
            if sub is not None:
                val = decode_value(sub.type_info, raw_data)
                sub.out_q.put(
                    {
                        "event": "sample",
                        "t": round(time.perf_counter() - sub.t0, 3),
                        "var": sub.var_name,
                        "value": val,
                    }
                )

    def _loop(self) -> None:
        try:
            self._init_pvi()
        except Exception as exc:
            self._init_error = exc
            self._ready.set()
            return
        self._ready.set()

        while not self._stop:
            did_work = False
            while True:
                try:
                    item = self._cmd_q.get_nowait()
                except queue.Empty:
                    break
                if item is None:
                    self._stop = True
                    break
                fn, fut = item
                did_work = True
                try:
                    fut.set_result(fn())
                except Exception as exc:
                    fut.set_exception(exc)

            if self._stop:
                break
            ev_count = self._drain_events()
            if not did_work and ev_count == 0:
                self._k32.WaitForSingleObject(self._event, 50)

        # Teardown on PVI thread
        for lid in list(self._subs):
            self._unlink(lid)
        for key in list(self._cpus):
            self._invalidate_cpu(key[0], key[1])
        self._unlink(self._dev_id)
        self._unlink(self._line_id)
        if self._dll is not None and self._h_pvi.value:
            self._dll.PviXDeinitialize(self._h_pvi)

    # --- Low-level read helpers (PVI thread only) ---

    def _read_str_growing(self, lid: int, access: int, initial: int = 65536, max_size: int = 16 * 1024 * 1024) -> str:
        assert self._dll is not None
        size = initial
        while True:
            buf = ctypes.create_string_buffer(size)
            rc = self._dll.PviXRead(self._h_pvi, lid, access, None, 0, buf, size)
            if rc != 0:
                raise pvidll.pvi_error(rc, f"PviXRead(acc={access})")
            raw = buf.raw
            nul = raw.find(b"\x00")
            if nul != -1 or size >= max_size:
                return (raw[:nul] if nul != -1 else raw).decode("mbcs", errors="replace")
            size = min(size * 2, max_size)

    def _read_bytes(self, lid: int, size: int) -> bytes:
        assert self._dll is not None
        buf = ctypes.create_string_buffer(max(size, 1))
        rc = self._dll.PviXRead(self._h_pvi, lid, pvidll.POBJ_ACC_DATA, None, 0, buf, max(size, 1))
        if rc != 0:
            raise pvidll.pvi_error(rc, "PviXRead(DATA)")
        return buf.raw

    def _read_batch(self, requests: list[tuple[int, int]]) -> list[bytes | PlcError]:
        """Read many (link_id, access) pairs: send every request first, then collect the responses.

        Failures are returned per item so one bad variable does not affect the others.
        """
        assert self._dll is not None
        results: dict[int, tuple[int, bytes]] = {}
        tokens: list[int] = []
        for lid, access in requests:
            self._read_token += 1
            token = self._read_token
            tokens.append(token)
            self._pending_reads[token] = results
            rc = self._dll.PviXReadRequest(
                self._h_pvi, lid, access, pvidll.PVI_HMSG_NIL, pvidll.SET_PVIFUNCTION, token
            )
            if rc != 0:
                self._pending_reads.pop(token, None)
                results[token] = (rc, b"")

        received = len(results)
        deadline = time.monotonic() + BATCH_IDLE_TIMEOUT_S
        while len(results) < len(tokens):
            handled = self._drain_events()
            if len(results) > received:
                received = len(results)
                deadline = time.monotonic() + BATCH_IDLE_TIMEOUT_S
            elif time.monotonic() >= deadline:
                break
            if handled == 0:
                self._k32.WaitForSingleObject(self._event, 50)

        out: list[bytes | PlcError] = []
        for token in tokens:
            res = results.get(token)
            if res is None:
                self._pending_reads.pop(token, None)
                out.append(PlcError("PVI_TIMEOUT", f"No PVI read response within {BATCH_IDLE_TIMEOUT_S:g}s"))
            elif res[0] != 0:
                out.append(pvidll.pvi_error(res[0], "PviXReadRequest"))
            else:
                out.append(res[1])
        return out

    def _read_values(self, entries: list[_VarEntry]) -> list[Any]:
        """Batch-read and decode variables; failed items are returned as PlcError."""
        raws = self._read_batch([(e.link_id, pvidll.POBJ_ACC_DATA) for e in entries])
        return [
            raw if isinstance(raw, PlcError) else decode_value(e.type_info, raw.ljust(e.type_info.data_size, b"\0"))
            for e, raw in zip(entries, raws)
        ]

    def _write_bytes(self, lid: int, data: bytes) -> None:
        assert self._dll is not None
        rc = self._dll.PviXWrite(self._h_pvi, lid, pvidll.POBJ_ACC_DATA, data, len(data), None, 0)
        if rc != 0:
            raise pvidll.pvi_error(rc, "PviXWrite(DATA)")

    # --- CPU / Task / Var caching (PVI thread only) ---

    def _invalidate_cpu(self, ip: str, port: int = 11169) -> None:
        cpu = self._cpus.pop((ip, port), None)
        if cpu is None:
            return
        self._cpu_by_link.pop(cpu.link_id, None)
        for v in cpu.vars.values():
            self._unlink(v.link_id)
        for _, tlid in cpu.tasks.values():
            self._unlink(tlid)
        self._unlink(cpu.link_id)

    def _get_cpu(self, ip: str, port: int = 11169, connect_timeout: float = 10.0) -> _CpuSession:
        self._ensure_line_device()
        key = (ip, port)
        cpu = self._cpus.get(key)
        if cpu is not None and cpu.connected:
            return cpu
        if cpu is not None:
            self._invalidate_cpu(ip, port)

        cname = f"@Pvi/LNANSL/TCP/c{os.getpid()}_{self._next_seq()}"
        cdesc = f'CD="/IP={ip} /COMT=2500 /PT={port}"'
        lid = self._create_obj(cname, pvidll.POBJ_CPU, cdesc, "EV=ep")
        cpu = _CpuSession(ip=ip, port=port, name=cname, link_id=lid)
        self._cpus[key] = cpu
        self._cpu_by_link[lid] = cpu

        deadline = time.monotonic() + connect_timeout
        while not cpu.connected and time.monotonic() < deadline:
            if self._drain_events() == 0:
                self._k32.WaitForSingleObject(self._event, 50)

        if not cpu.connected:
            # Fallback: try a synchronous STATUS read
            try:
                self._read_str_growing(lid, pvidll.POBJ_ACC_STATUS, initial=256, max_size=4096)
                cpu.connected = True
            except PlcError:
                err_code = cpu.last_err or 11020
                self._invalidate_cpu(ip, port)
                raise pvidll.pvi_error(err_code, f"Connect {ip}:{port}")
        return cpu

    def _get_task(self, cpu: _CpuSession, task_name: str) -> tuple[str, int]:
        if task_name in cpu.tasks:
            return cpu.tasks[task_name]
        tname = f"{cpu.name}/t{self._next_seq()}"
        tlid = self._create_obj(tname, pvidll.POBJ_TASK, f'CD="{task_name}"', "EV=e")
        cpu.tasks[task_name] = (tname, tlid)
        return tname, tlid

    def _get_vars(self, cpu: _CpuSession, names: list[str]) -> dict[str, _VarEntry | PlcError]:
        """Resolve variables, batch-reading the types of those not cached yet; failures map to PlcError."""
        out: dict[str, _VarEntry | PlcError] = {}
        created: list[tuple[str, int]] = []
        for full_name in dict.fromkeys(names):
            if full_name in cpu.vars:
                out[full_name] = cpu.vars[full_name]
                continue
            try:
                task_name, var_path = _split_var_name(full_name)
                parent_name = self._get_task(cpu, task_name)[0] if task_name else cpu.name
                vname = f"{parent_name}/v{self._next_seq()}"
                created.append((full_name, self._create_obj(vname, pvidll.POBJ_PVAR, f'CD="{var_path}" RF=0', "EV=e")))
            except PlcError as exc:
                out[full_name] = exc

        accesses = (pvidll.POBJ_ACC_TYPE_EXTERN, pvidll.POBJ_ACC_TYPE_INTERN)
        raws = self._read_batch([(lid, acc) for _, lid in created for acc in accesses])
        for i, (full_name, lid) in enumerate(created):
            texts: list[str] = []
            for raw in raws[2 * i : 2 * i + 2]:
                if isinstance(raw, PlcError):
                    out[full_name] = raw
                    break
                texts.append(raw.split(b"\0", 1)[0].decode("mbcs", errors="replace"))
            else:
                try:
                    entry = _VarEntry(link_id=lid, type_info=parse_type_string(*texts))
                except ValueError as exc:
                    out[full_name] = PlcError("PVI_ERROR", f"Cannot parse type of '{full_name}': {exc}")
                else:
                    cpu.vars[full_name] = out[full_name] = entry
                    continue
            self._unlink(lid)
        return out

    def _get_var(self, cpu: _CpuSession, full_name: str) -> _VarEntry:
        entry = self._get_vars(cpu, [full_name])[full_name]
        if isinstance(entry, PlcError):
            raise entry
        return entry

    # --- Operations (called via self.call) ---

    def _op_info(self, ip: str, port: int) -> dict[str, Any]:
        cpu = self._get_cpu(ip, port)
        st_raw = self._read_str_growing(cpu.link_id, pvidll.POBJ_ACC_STATUS, initial=256, max_size=4096)
        st_kv = {k: v.strip('"') for k, v in _KV_RE.findall(st_raw)}
        st_val = st_kv.get("ST", st_raw)

        ci_raw = self._read_str_growing(cpu.link_id, pvidll.POBJ_ACC_CPU_INFO, initial=4096, max_size=65536)
        ci_kv = {k: v.strip('"') for k, v in _KV_RE.findall(ci_raw)}
        cpu_type = ci_kv.get("CT") or ci_kv.get("CPUType") or ""

        ar_ver = ci_kv.get("ARVersion") or ci_kv.get("SWV") or ""
        if not ar_ver:
            try:
                ar_ver = self._read_str_growing(cpu.link_id, pvidll.POBJ_ACC_VERSION, initial=256, max_size=4096).strip()
            except PlcError:
                ar_ver = ""

        tasks_raw = self._read_str_growing(cpu.link_id, pvidll.POBJ_ACC_LIST_TASK)
        tasks = [t.strip() for t in tasks_raw.split("\t") if t.strip()]
        return {
            "ip": ip,
            "pvi": self.pvi_family,
            "cpu_type": cpu_type,
            "ar_version": ar_ver,
            "run_state": _map_run_state(st_val),
            "status": st_raw,
            "tasks": tasks,
            "cpu_info": ci_kv,
        }

    def _op_list(self, ip: str, port: int, task: str | None, pattern: str | None) -> dict[str, Any]:
        cpu = self._get_cpu(ip, port)
        lid = self._get_task(cpu, task)[1] if task else cpu.link_id
        raw = self._read_str_growing(lid, pvidll.POBJ_ACC_LIST_PVAR)
        names = [item.split(" ", 1)[0].strip() for item in raw.split("\t") if item.strip()]
        if pattern:
            names = [n for n in names if fnmatch.fnmatchcase(n, pattern)]
        return {"task": task, "variables": names, "count": len(names)}

    def _op_read(self, ip: str, port: int, var_names: list[str]) -> dict[str, Any]:
        cpu = self._get_cpu(ip, port)
        values: dict[str, Any] = {}
        types: dict[str, str] = {}
        errors: dict[str, dict[str, str]] = {}

        def _fail(name: str, exc: PlcError) -> None:
            errors[name] = {"code": exc.code, "message": exc.message}

        roots = self._get_vars(cpu, var_names)
        leaves: list[str] = []
        for name, entry in roots.items():
            if isinstance(entry, PlcError):
                _fail(name, entry)
                continue
            try:
                leaves.extend(expand_leaves(name, entry.type_info))
            except PlcError as exc:
                _fail(name, exc)

        ready: list[tuple[str, _VarEntry]] = []
        for leaf, entry in self._get_vars(cpu, leaves).items():
            if isinstance(entry, PlcError):
                _fail(leaf, entry)
            else:
                ready.append((leaf, entry))

        for (leaf, entry), val in zip(ready, self._read_values([e for _, e in ready])):
            if isinstance(val, PlcError):
                _fail(leaf, val)
            else:
                values[leaf] = val
                types[leaf] = entry.type_info.vt

        return {"values": values, "types": types, "errors": errors}

    def _op_write(self, ip: str, port: int, items: list[tuple[str, Any]], execute: bool) -> dict[str, Any]:
        cpu = self._get_cpu(ip, port)
        # Pre-check ALL variables before writing any
        prepared: list[tuple[str, _VarEntry, Any, bytes, Any]] = []
        for name, raw_val in items:
            entry = self._get_var(cpu, name)
            if entry.type_info.vt == "struct":
                raise PlcError("STRUCT_WRITE_UNSUPPORTED", f"Cannot write struct '{name}'; write leaf members instead")
            if not entry.type_info.writable:
                raise PlcError("POLICY_DENIED", f"Variable '{name}' is read-only (AT={entry.type_info.at})")
            parsed_val = parse_cli_value(raw_val) if isinstance(raw_val, str) else raw_val
            encoded = encode_value(entry.type_info, parsed_val)
            before = decode_value(entry.type_info, self._read_bytes(entry.link_id, entry.type_info.data_size))
            prepared.append((name, entry, parsed_val, encoded, before))

        if not execute:
            return {
                "executed": False,
                "planned": [
                    {"var": name, "type": entry.type_info.vt, "before": before, "value": parsed_val}
                    for name, entry, parsed_val, _, before in prepared
                ],
            }

        results: list[dict[str, Any]] = []
        for name, entry, parsed_val, encoded, before in prepared:
            self._write_bytes(entry.link_id, encoded)
            rb_raw = self._read_bytes(entry.link_id, entry.type_info.data_size)
            readback = decode_value(entry.type_info, rb_raw)
            expected = decode_value(entry.type_info, encoded)
            results.append(
                {
                    "var": name,
                    "before": before,
                    "written": expected,
                    "readback": readback,
                    "verified": readback == expected,
                }
            )
        return {"executed": True, "results": results}

    def _op_restart(self, ip: str, port: int, mode: str, timeout: float) -> dict[str, Any]:
        assert self._dll is not None
        cpu = self._get_cpu(ip, port)
        st_before = self._read_str_growing(cpu.link_id, pvidll.POBJ_ACC_STATUS, initial=256, max_size=4096)
        before_state = _map_run_state(dict(_KV_RE.findall(st_before)).get("ST", st_before))

        pil_cmd = "WarmStart" if mode == "warm" else "ColdStart"
        payload = f"ST={pil_cmd}\0".encode("ascii")
        t0 = time.monotonic()
        rc = self._dll.PviXWrite(self._h_pvi, cpu.link_id, pvidll.POBJ_ACC_STATUS, payload, len(payload), None, 0)
        if rc != 0:
            # Fallback to PVITransfer PIL
            res = pvitransfer.run([pvitransfer.connection_line(ip, port=port, wt=10), pil_cmd], pvi_family=self.pvi_family, timeout=min(timeout, 60.0))
            if res["completion"] != "success":
                raise PlcError("PVITRANSFER_FAILED", f"Fallback PIL {pil_cmd} failed", data={"log": res["log_path"]})

        # Wait for restart cycle (disconnect + reconnect)
        deadline = t0 + max(timeout, 15.0)
        saw_disconnect = False
        while time.monotonic() < min(t0 + 4.0, deadline):
            self._drain_events()
            if not cpu.connected:
                saw_disconnect = True
                break
            self._k32.WaitForSingleObject(self._event, 50)

        after_state = "UNKNOWN"
        while time.monotonic() < deadline:
            self._drain_events()
            if saw_disconnect and not cpu.connected:
                self._k32.WaitForSingleObject(self._event, 100)
                continue
            try:
                st_now = self._read_str_growing(cpu.link_id, pvidll.POBJ_ACC_STATUS, initial=256, max_size=4096)
                after_state = _map_run_state(dict(_KV_RE.findall(st_now)).get("ST", st_now))
                if after_state in ("RUN", "SERV", "DIAG") and (time.monotonic() - t0) >= 1.5:
                    break
            except PlcError:
                pass
            time.sleep(0.25)

        if after_state not in ("RUN", "SERV", "DIAG"):
            raise PlcError("PVI_TIMEOUT", f"PLC did not recover after {mode} restart (last state={after_state})")
        # Invalidate cached var/task links on restart so fresh handles are created next time
        self._invalidate_cpu(ip, port)
        return {"executed": True, "mode": mode, "before": before_state, "after": after_state, "elapsed_s": round(time.monotonic() - t0, 2)}

    # --- Public dispatch & watch ---

    def dispatch(self, op: str, target: dict[str, Any] | None, args: dict[str, Any], timeout: float = 60.0) -> Any:
        ip = str((target or {}).get("ip") or "")
        port = int((target or {}).get("port") or 11169)
        if op == "info":
            return self.call(lambda: self._op_info(ip, port), timeout=timeout)
        if op == "list":
            return self.call(lambda: self._op_list(ip, port, args.get("task"), args.get("filter")), timeout=timeout)
        if op == "read":
            return self.call(lambda: self._op_read(ip, port, list(args.get("vars") or [])), timeout=timeout)
        if op == "write":
            items = [(str(x["var"]), x["value"]) for x in (args.get("items") or [])]
            return self.call(lambda: self._op_write(ip, port, items, bool(args.get("execute"))), timeout=timeout)
        if op == "restart":
            return self.call(lambda: self._op_restart(ip, port, str(args.get("mode") or "warm"), timeout), timeout=timeout + 5.0)
        if op == "invalidate":
            self.call(lambda: self._invalidate_cpu(ip, port), timeout=10.0)
            return {"invalidated": ip}
        raise PlcError("USAGE", f"Unknown PVI op: {op}")

    def watch(
        self,
        target: dict[str, Any],
        args: dict[str, Any],
        emit: Callable[[list[dict[str, Any]]], None],
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        ip = str(target["ip"])
        port = int(target.get("port") or 11169)
        var_names = list(args.get("vars") or [])
        interval = max(int(args.get("interval") or 100), 1)
        duration = args.get("duration")
        max_count = args.get("count")

        out_q: queue.Queue[dict[str, Any]] = queue.Queue()
        t0 = time.perf_counter()  # monotonic() only has ~15.6 ms resolution, coarser than the event rate

        def _setup() -> tuple[int, list[int], list[tuple[str, Any]]]:
            cpu = self._get_cpu(ip, port)
            leaves: list[str] = []
            for vn, entry in self._get_vars(cpu, var_names).items():
                if isinstance(entry, PlcError):
                    raise entry
                leaves.extend(expand_leaves(vn, entry.type_info, max_leaves=256))
            leaves = list(dict.fromkeys(leaves))
            if len(leaves) > 256:
                raise PlcError("USAGE", f"Watch leaf count {len(leaves)} exceeds limit of 256")

            entries: list[_VarEntry] = []
            for entry in self._get_vars(cpu, leaves).values():
                if isinstance(entry, PlcError):
                    raise entry
                entries.append(entry)
            initial_samples = list(zip(leaves, self._read_values(entries)))
            for _, val in initial_samples:
                if isinstance(val, PlcError):
                    raise val

            sub_lids: list[int] = []
            try:
                for leaf, le in zip(leaves, entries):
                    task_name, var_path = _split_var_name(leaf)
                    parent_name = self._get_task(cpu, task_name)[0] if task_name else cpu.name
                    sname = f"{parent_name}/w{self._next_seq()}"
                    # AT=e: the PLC checks for changes every RF ms and pushes them (polled variables bottom out at ~62 ms)
                    slid = self._create_obj(sname, pvidll.POBJ_PVAR, f'CD="{var_path}" RF={interval} AT=re', "EV=ed")
                    sub_lids.append(slid)
                    self._subs[slid] = _SubBinding(var_name=leaf, type_info=le.type_info, out_q=out_q, t0=t0)
                self._cpu_sub_queues.setdefault(cpu.link_id, set()).add(out_q)
            except Exception:
                for slid in sub_lids:
                    self._subs.pop(slid, None)
                    self._unlink(slid)
                raise
            return cpu.link_id, sub_lids, initial_samples

        cpu_lid, sub_lids, initial_samples = self.call(_setup, timeout=30.0)
        samples = 0
        per_var: dict[str, int] = {}
        stream_err: PlcError | None = None

        try:
            t_init = round(time.perf_counter() - t0, 3)
            first = [{"event": "sample", "t": t_init, "var": leaf, "value": val} for leaf, val in initial_samples]
            if max_count is not None:
                first = first[:max_count]
            emit(first)
            samples = len(first)
            per_var = {ev["var"]: 1 for ev in first}

            deadline = (t0 + float(duration)) if duration is not None else None
            while True:
                if max_count is not None and samples >= max_count:
                    break
                if cancel_event is not None and cancel_event.is_set():
                    break
                wait_s = 0.2
                if deadline is not None:
                    rem = deadline - time.perf_counter()
                    if rem <= 0:
                        break
                    wait_s = min(wait_s, rem)
                try:
                    batch = [out_q.get(timeout=wait_s)]
                except queue.Empty:
                    continue
                # Hand over everything already queued at once; one message per sample cannot keep up at high rates.
                limit = MAX_EMIT_BATCH if max_count is None else min(MAX_EMIT_BATCH, max_count - samples)
                while batch[-1]["event"] != "error" and len(batch) < limit:
                    try:
                        batch.append(out_q.get_nowait())
                    except queue.Empty:
                        break
                emit(batch)
                for ev in batch:
                    if ev["event"] == "error":
                        stream_err = PlcError(str(ev["code"]), str(ev["message"]))
                        break
                    samples += 1
                    per_var[ev["var"]] = per_var.get(ev["var"], 0) + 1
                if stream_err is not None:
                    break
        finally:
            def _teardown() -> None:
                for slid in sub_lids:
                    self._subs.pop(slid, None)
                    self._unlink(slid)
                qset = self._cpu_sub_queues.get(cpu_lid)
                if qset is not None:
                    qset.discard(out_q)
            try:
                self.call(_teardown, timeout=10.0)
            except Exception:
                pass

        if stream_err is not None:
            raise stream_err
        return {"samples": samples, "duration_s": round(time.perf_counter() - t0, 3), "per_var_counts": per_var}
