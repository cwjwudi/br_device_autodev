"""PviHost batch read and event subscription tests against an in-memory fake PVI DLL."""

from __future__ import annotations

import struct
import threading
import time
import unittest
from collections import deque
from typing import Any
from unittest import mock

from br_plc_toolchain.errors import PlcError
from br_plc_toolchain.pvi import dll as pvidll
from br_plc_toolchain.pvi import host as host_mod
from br_plc_toolchain.pvi.host import PviHost

U32 = "VT=u32 VL=4 VN=1"
TARGET = {"ip": "127.0.0.9", "port": 11169}


class FakeDll:
    """Models link objects plus a response queue of (lParam, LinkID, nType, ErrCode, payload)."""

    def __init__(self, variables: dict[str, tuple[str, bytes]]) -> None:
        self.variables = variables
        self.links: dict[int, dict[str, Any]] = {}
        self.queue: deque[tuple[int, int, int, int, bytes]] = deque()
        self.current: dict[int, tuple[int, int, int, int, bytes]] = {}
        self.unlinked: list[int] = []
        self.next_id = 100
        self.ref = 0
        self.sync_reads = 0
        self.hold = False  # collect responses in self.held instead of delivering them
        self.held: list[tuple[int, int, int, int, bytes]] = []
        self.data_errors: dict[str, int] = {}
        self.sub_error = 0

    def _cd(self, lid: int) -> str:
        return self.links[lid]["desc"].split('CD="', 1)[1].split('"', 1)[0]

    def PviXCreate(self, _h, lid_ref, _name, otype, desc, _msg, _no, _par, ldesc) -> int:
        self.next_id += 1
        lid_ref._obj.value = self.next_id
        self.links[self.next_id] = {"otype": otype, "desc": desc.decode(), "ldesc": ldesc.decode()}
        if otype == pvidll.POBJ_CPU:
            self.queue.append((0, self.next_id, pvidll.POBJ_EVENT_ERROR, 0, b""))
        if ldesc == b"EV=ed":
            if self.sub_error:
                self.queue.append((0, self.next_id, pvidll.POBJ_EVENT_ERROR, self.sub_error, b""))
            else:
                self.push(self.next_id)
        return 0

    def push(self, lid: int) -> None:
        self.queue.append((0, lid, pvidll.POBJ_EVENT_DATA, 0, self.variables[self._cd(lid)][1]))

    def PviXUnlink(self, _h, lid) -> int:
        self.unlinked.append(lid)
        return 0

    def PviXReadRequest(self, _h, lid, access, _msg, _no, token) -> int:
        name = self._cd(lid)
        if name not in self.variables:
            resp = (token, lid, access, 11033, b"")
        elif access == pvidll.POBJ_ACC_DATA:
            err = self.data_errors.get(name, 0)
            resp = (token, lid, access, err, b"" if err else self.variables[name][1])
        else:
            resp = (token, lid, access, 0, self.variables[name][0].encode() + b"\0")
        if self.hold:
            self.held.append(resp)
        else:
            self.queue.appendleft(resp)  # reversed: responses arrive out of order
        return 0

    def PviXRead(self, *_a) -> int:
        self.sync_reads += 1
        return 12058

    def PviXGetNextResponse(self, _h, w, lp, _hm, _ev) -> int:
        if not self.queue:
            w._obj.value = 0
            return 0
        self.ref += 1
        item = self.queue.popleft()
        self.current[self.ref] = item
        w._obj.value, lp._obj.value = self.ref, item[0]
        return 0

    def PviXGetResponseInfo(self, _h, w, _lp, dlen, info, _size) -> int:
        _, lid, ntype, err, payload = self.current[w.value]
        dlen._obj.value = len(payload)
        info._obj.LinkID, info._obj.nType, info._obj.ErrCode = lid, ntype, err
        return 0

    def PviXReadResponse(self, _h, w, buf, size) -> int:
        _, _, _, err, payload = self.current.pop(w.value)
        if buf is not None and size:
            buf[: len(payload)] = payload
        return err

    def PviXDeinitialize(self, _h) -> int:
        return 0


class PviHostTests(unittest.TestCase):
    def make_host(self, variables: dict[str, tuple[str, bytes]]) -> tuple[PviHost, FakeDll]:
        host, dll = PviHost(4), FakeDll(variables)

        def _init() -> None:
            host._dll = dll  # type: ignore[assignment]
            host._ensure_line_device()

        host._init_pvi = _init  # type: ignore[method-assign]
        host.start()
        self.addCleanup(host.close)
        return host, dll

    @staticmethod
    def u32_vars(n: int) -> dict[str, tuple[str, bytes]]:
        return {f"v{i}": (U32, struct.pack("<L", i)) for i in range(n)}

    def read(self, host: PviHost, *names: str) -> dict[str, Any]:
        return host.dispatch("read", TARGET, {"vars": list(names)})

    def test_batch_read_matches_out_of_order_responses(self) -> None:
        host, dll = self.make_host(self.u32_vars(100))
        names = [f"v{i}" for i in range(100)]
        for _ in range(2):  # cold, then with cached types
            res = self.read(host, *names)
            self.assertEqual(res["values"], {n: i for i, n in enumerate(names)})
            self.assertEqual(list(res["values"]), names)
            self.assertEqual(res["errors"], {})
        self.assertEqual(dll.sync_reads, 0)
        self.assertEqual(host._pending_reads, {})

    def test_failed_variables_do_not_affect_others(self) -> None:
        host, dll = self.make_host(self.u32_vars(3))
        dll.data_errors["v1"] = 4808
        res = self.read(host, "v0", "v1", "missing", "v2")
        self.assertEqual(res["values"], {"v0": 0, "v2": 2})
        self.assertEqual(res["errors"]["v1"]["code"], "PVI_UNREACHABLE")
        self.assertEqual(res["errors"]["missing"]["code"], "VAR_NOT_FOUND")
        self.assertEqual(len(dll.unlinked), 1)  # the unresolved variable is not leaked

    def test_struct_is_expanded_and_read_in_batch(self) -> None:
        host, _ = self.make_host({
            "s": ("VT=struct VL=8 VN=1 {.a VT=u32 VL=4 VN=1} {.b VT=u32 VL=4 VN=1}", bytes(8)),
            "s.a": (U32, struct.pack("<L", 7)),
            "s.b": (U32, struct.pack("<L", 8)),
        })
        res = self.read(host, "s")
        self.assertEqual(res["values"], {"s.a": 7, "s.b": 8})
        self.assertEqual(res["types"], {"s.a": "u32", "s.b": "u32"})

    def test_timeout_is_reported_and_late_responses_are_dropped(self) -> None:
        host, dll = self.make_host(self.u32_vars(2))
        self.read(host, "v0", "v1")
        with mock.patch.object(host_mod, "BATCH_IDLE_TIMEOUT_S", 0.1):
            dll.hold = True
            res = self.read(host, "v0", "v1")
        self.assertEqual({e["code"] for e in res["errors"].values()}, {"PVI_TIMEOUT"})
        self.assertEqual(host._pending_reads, {})
        dll.hold = False
        late = [(t, lid, nt, err, b"\xff" * 4) for t, lid, nt, err, _ in dll.held]
        dll.queue.extend(late)
        self.assertEqual(self.read(host, "v0", "v1")["values"], {"v0": 0, "v1": 1})

    def test_manager_disconnect_fails_pending_reads_immediately(self) -> None:
        host, dll = self.make_host(self.u32_vars(1))
        self.read(host, "v0")
        dll.hold = True
        dll.queue.append((0, 0, pvidll.POBJ_EVENT_PVI_DISCONN, 0, b""))
        t0 = time.monotonic()
        res = host.call(lambda: host._read_batch([(next(iter(host._cpus.values())).vars["v0"].link_id, 11)]))
        self.assertLess(time.monotonic() - t0, 5.0)
        self.assertIsInstance(res[0], PlcError)
        self.assertEqual(res[0].code, "PVI_UNREACHABLE")

    def test_watch_uses_event_variables_and_survives_concurrent_read(self) -> None:
        host, dll = self.make_host(self.u32_vars(2))
        events: list[dict[str, Any]] = []
        out: dict[str, Any] = {}
        started = threading.Event()

        def _emit(batch: list[dict[str, Any]]) -> None:
            events.extend(batch)
            if len(events) >= 4:
                started.set()

        th = threading.Thread(
            target=lambda: out.update(host.watch(TARGET, {"vars": ["v0", "v1"], "interval": 10, "count": 6}, _emit))
        )
        th.start()
        self.assertTrue(started.wait(5.0))
        subs = [(lid, o) for lid, o in dll.links.items() if o["ldesc"] == "EV=ed"]
        self.assertEqual([o["desc"] for _, o in subs], ['CD="v0" RF=10 AT=re', 'CD="v1" RF=10 AT=re'])

        # Read responses share nType 11 with data events and must not leak into the stream.
        self.assertEqual(self.read(host, "v0", "v1")["values"], {"v0": 0, "v1": 1})
        self.assertEqual(len(events), 4)
        dll.variables["v1"] = (U32, struct.pack("<L", 42))
        dll.push(subs[1][0])
        dll.push(subs[1][0])
        th.join(5.0)
        self.assertFalse(th.is_alive())
        self.assertEqual(out["samples"], 6)
        self.assertEqual([e["value"] for e in events], [0, 1, 0, 1, 42, 42])
        self.assertTrue({lid for lid, _ in subs} <= set(dll.unlinked))
        self.assertEqual(host.active_subscriptions(), 0)

    def test_watch_reports_subscription_error(self) -> None:
        host, dll = self.make_host(self.u32_vars(1))
        dll.sub_error = 4813
        with self.assertRaises(PlcError) as cm:
            host.watch(TARGET, {"vars": ["v0"], "interval": 10, "duration": 5}, lambda _e: None)
        self.assertEqual(cm.exception.code, "VAR_NOT_FOUND")
        self.assertIn("v0", cm.exception.message)

    def test_watch_count_is_exact_when_samples_are_batched(self) -> None:
        host, _ = self.make_host(self.u32_vars(5))
        for count, sizes in ((3, [3]), (7, None)):
            batches: list[int] = []
            res = host.watch(
                TARGET, {"vars": [f"v{i}" for i in range(5)], "interval": 10, "count": count},
                lambda b: batches.append(len(b)),
            )
            self.assertEqual((res["samples"], sum(batches), sum(res["per_var_counts"].values())), (count,) * 3)
            if sizes is not None:
                self.assertEqual(batches, sizes)

    def test_watch_missing_variable_raises(self) -> None:
        host, _ = self.make_host({})
        with self.assertRaises(PlcError) as cm:
            host.watch(TARGET, {"vars": ["nope"], "duration": 1}, lambda _e: None)
        self.assertEqual(cm.exception.code, "VAR_NOT_FOUND")


if __name__ == "__main__":
    unittest.main()
