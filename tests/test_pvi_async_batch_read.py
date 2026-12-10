"""Unit and fault-injection tests for Phase 5.1 async PVI C-API batch read."""

from __future__ import annotations

import ctypes
import struct
from collections import deque
from ctypes import wintypes
from typing import Any

import pytest

from br_plc_toolchain.backends.pvi.c_batch import (
    PviBatchTransportError,
    PviCApi,
    get_batch_read_mode,
    read_many_async,
)
from br_plc_toolchain.backends.pvi.models import PviTarget, VariableRef
from br_plc_toolchain.backends.pvi.worker import PviWorker


class _FakeResponseInfo(ctypes.Structure):
    _fields_ = [
        ("LinkID", wintypes.DWORD),
        ("nMode", wintypes.DWORD),
        ("nType", wintypes.DWORD),
        ("ErrCode", wintypes.DWORD),
        ("Status", wintypes.DWORD),
    ]


class _FakeTypeDesc:
    def __init__(self, fmt: str = "<i"):
        self._fmt = fmt

    def get_buffer_size(self) -> int:
        return struct.calcsize(self._fmt)


class _FakePviVariable:
    def __init__(self, name: str, link_id: int, fmt: str = "<i", data_type: str = "i32"):
        self.name = name
        self._linkID = link_id
        self.dataType = data_type
        self.readable = True
        self.writable = True
        self._type_description = _FakeTypeDesc(fmt)
        self._fmt = fmt
        self._value: Any = None
        self.serial_reads = 0

    @property
    def value(self) -> Any:
        self.serial_reads += 1
        return self._value

    def _readValueFromBuffer(self, buf: bytes) -> Any:
        return struct.unpack(self._fmt, buf)[0]


class _FakePviHarness:
    """In-memory mock of PviCom64.dll async response queue."""

    def __init__(self) -> None:
        self.requests: list[tuple[int, int]] = []  # (link_id, tag)
        self.cancelled_links: list[int] = []
        self.released_wparams: list[int] = []
        self.responses: deque[tuple[int, int, int, int, bytes]] = deque()
        # (wparam, tag, link_id, err_code, payload, optional n_type override)
        self._by_wparam: dict[int, tuple[int, int, int, bytes, int]] = {}
        self._next_wparam = 100
        self.request_errors: dict[int, int] = {}
        self.read_response_errors: dict[int, int] = {}

    def enqueue_response(
        self,
        *,
        tag: int,
        link_id: int,
        err_code: int = 0,
        payload: bytes = b"",
        n_type: int = 11,
    ) -> None:
        wp = self._next_wparam
        self._next_wparam += 1
        self._by_wparam[wp] = (tag, link_id, err_code, payload, n_type)
        self.responses.append((wp, tag, link_id, err_code, payload))

    def build_api(self) -> PviCApi:
        harness = self

        def pvi_read_request(h_pvi, link_id, n_access, h_res_msg, res_msg_no, res_param):
            harness.requests.append((int(link_id), int(res_param)))
            return harness.request_errors.get(int(link_id), 0)

        def pvi_get_next_response(h_pvi, pw_param, pl_param, ph_msg, h_event):
            if not harness.responses:
                pw_param._obj.value = 0
                pl_param._obj.value = 0
                return 0
            wp, tag, _link_id, _err, _payload = harness.responses.popleft()
            pw_param._obj.value = wp
            pl_param._obj.value = tag
            return 0

        def pvi_get_response_info(h_pvi, w_param, p_param, p_data_len, p_info, info_len):
            wp = int(w_param.value if hasattr(w_param, "value") else w_param)
            _tag, link_id, err_code, payload, n_type = harness._by_wparam[wp]
            p_data_len._obj.value = len(payload)
            p_info._obj.LinkID = link_id
            p_info._obj.nMode = 2
            p_info._obj.nType = n_type
            p_info._obj.ErrCode = err_code
            p_info._obj.Status = 0
            return 0

        def pvi_read_response(h_pvi, w_param, p_data, data_len):
            wp = int(w_param.value if hasattr(w_param, "value") else w_param)
            harness.released_wparams.append(wp)
            _tag, link_id, _err_code, payload, _n_type = harness._by_wparam[wp]
            rc = harness.read_response_errors.get(link_id, 0)
            if rc != 0:
                return rc
            if p_data is not None and payload:
                buf = p_data._obj
                ctypes.memmove(buf, payload, min(len(payload), int(data_len)))
            return 0

        def pvi_write(h_pvi, link_id, n_access, p_data, data_len, p_rst, rst_len):
            if int(n_access) == 128:  # POBJ_ACC_CANCEL
                harness.cancelled_links.append(int(link_id))
            return 0

        return PviCApi(
            PviXReadRequest=pvi_read_request,
            PviXGetNextResponse=pvi_get_next_response,
            PviXGetResponseInfo=pvi_get_response_info,
            PviXReadResponse=pvi_read_response,
            PviXWrite=pvi_write,
            T_RESPONSE_INFO=_FakeResponseInfo,
            POBJ_ACC_DATA=11,
            POBJ_ACC_CANCEL=128,
            PVI_HMSG_NIL=1,
            SET_PVIFUNCTION=0xFFFFFFFC,
        )


def test_async_batch_read_out_of_order_responses():
    harness = _FakePviHarness()
    api = harness.build_api()

    refs = [
        VariableRef(name="v0", scope="global"),
        VariableRef(name="v1", scope="global"),
        VariableRef(name="v2", scope="global"),
        VariableRef(name="v3", scope="global"),
    ]
    vars_ = [
        _FakePviVariable("v0", 10, "<i", "i32"),
        _FakePviVariable("v1", 20, "<f", "f32"),
        _FakePviVariable("v2", 30, "<i", "i32"),
        _FakePviVariable("v3", 40, "<h", "i16"),
    ]
    items = [
        (ref, var, (f"@Pvi/CPU/{ref.name}", var.dataType, True, True))
        for ref, var in zip(refs, vars_)
    ]

    # Intercept PviXReadRequest to enqueue responses in reverse (out-of-order) sequence.
    orig_req = api.PviXReadRequest
    submitted: list[tuple[int, int]] = []

    def submit_and_queue(h_pvi, link_id, n_access, h_res_msg, res_msg_no, res_param):
        rc = orig_req(h_pvi, link_id, n_access, h_res_msg, res_msg_no, res_param)
        submitted.append((int(link_id), int(res_param)))
        if len(submitted) == 4:
            payloads = {
                10: struct.pack("<i", 101),
                20: struct.pack("<f", 3.5),
                30: struct.pack("<i", -42),
                40: struct.pack("<h", 7),
            }
            for lid, tag in reversed(submitted):
                harness.enqueue_response(tag=tag, link_id=lid, payload=payloads[lid])
        return rc

    api.PviXReadRequest = submit_and_queue

    results = read_many_async(
        h_pvi=1,
        connection=None,
        items=items,
        target_name="arsim",
        timeout_s=2.0,
        poll_sleep_s=0.0,
        c_api=api,
    )

    assert [r["ok"] for r in results] == [True, True, True, True]
    assert [r["variable"] for r in results] == ["v0", "v1", "v2", "v3"]
    assert results[0]["value"] == 101
    assert results[1]["value"] == pytest.approx(3.5)
    assert results[2]["value"] == -42
    assert results[3]["value"] == 7
    assert len(harness.released_wparams) == 4


def test_async_batch_read_isolates_single_variable_error():
    harness = _FakePviHarness()
    api = harness.build_api()

    refs = [
        VariableRef(name="good1", scope="global"),
        VariableRef(name="missing", scope="global"),
        VariableRef(name="good2", scope="global"),
    ]
    vars_ = [
        _FakePviVariable("good1", 11),
        _FakePviVariable("missing", 12),
        _FakePviVariable("good2", 13),
    ]
    items = [(r, v, (r.name, v.dataType, True, True)) for r, v in zip(refs, vars_)]

    orig_req = api.PviXReadRequest
    submitted: list[tuple[int, int]] = []

    def submit_and_queue(h_pvi, link_id, n_access, h_res_msg, res_msg_no, res_param):
        rc = orig_req(h_pvi, link_id, n_access, h_res_msg, res_msg_no, res_param)
        submitted.append((int(link_id), int(res_param)))
        if len(submitted) == 3:
            harness.enqueue_response(tag=submitted[2][1], link_id=13, payload=struct.pack("<i", 22))
            harness.enqueue_response(tag=submitted[1][1], link_id=12, err_code=4808)
            harness.enqueue_response(tag=submitted[0][1], link_id=11, payload=struct.pack("<i", 11))
        return rc

    api.PviXReadRequest = submit_and_queue

    results = read_many_async(
        h_pvi=1,
        connection=None,
        items=items,
        target_name="arsim",
        timeout_s=2.0,
        poll_sleep_s=0.0,
        c_api=api,
    )

    assert results[0]["ok"] is True and results[0]["value"] == 11
    assert results[1]["ok"] is False and "4808" in results[1]["error"]
    assert results[2]["ok"] is True and results[2]["value"] == 22
    assert harness.cancelled_links == []


def test_async_batch_read_timeout_cancels_pending_requests():
    harness = _FakePviHarness()
    api = harness.build_api()

    refs = [VariableRef(name="a", scope="global"), VariableRef(name="b", scope="global")]
    vars_ = [_FakePviVariable("a", 101), _FakePviVariable("b", 102)]
    items = [(r, v, (r.name, v.dataType, True, True)) for r, v in zip(refs, vars_)]

    # Enqueue only 1 of 2 responses so the second times out.
    orig_req = api.PviXReadRequest

    def submit_first_only(h_pvi, link_id, n_access, h_res_msg, res_msg_no, res_param):
        rc = orig_req(h_pvi, link_id, n_access, h_res_msg, res_msg_no, res_param)
        if int(link_id) == 101:
            harness.enqueue_response(tag=int(res_param), link_id=101, payload=struct.pack("<i", 5))
        return rc

    api.PviXReadRequest = submit_first_only

    with pytest.raises(PviBatchTransportError, match="PVI_OPERATION_TIMEOUT"):
        read_many_async(
            h_pvi=1,
            connection=None,
            items=items,
            target_name="arsim",
            timeout_s=0.08,
            poll_sleep_s=0.005,
            c_api=api,
        )

    assert harness.cancelled_links == [102]


def test_async_batch_read_transport_error_cancels_and_marks_worker_dirty():
    harness = _FakePviHarness()
    api = harness.build_api()

    refs = [VariableRef(name="a", scope="global"), VariableRef(name="b", scope="global")]
    vars_ = [_FakePviVariable("a", 201), _FakePviVariable("b", 202)]
    items = [(r, v, (r.name, v.dataType, True, True)) for r, v in zip(refs, vars_)]

    orig_req = api.PviXReadRequest
    submitted: list[tuple[int, int]] = []

    def submit_and_fail_transport(h_pvi, link_id, n_access, h_res_msg, res_msg_no, res_param):
        rc = orig_req(h_pvi, link_id, n_access, h_res_msg, res_msg_no, res_param)
        submitted.append((int(link_id), int(res_param)))
        if len(submitted) == 2:
            # First response carries transport error 12059 while 202 is still pending.
            harness.enqueue_response(tag=submitted[0][1], link_id=201, err_code=12059)
        return rc

    api.PviXReadRequest = submit_and_fail_transport

    with pytest.raises(PviBatchTransportError, match="Pvi-Error 12059"):
        read_many_async(
            h_pvi=1,
            connection=None,
            items=items,
            target_name="arsim",
            timeout_s=1.0,
            poll_sleep_s=0.0,
            c_api=api,
        )

    assert harness.cancelled_links == [202]


def test_async_batch_read_forwards_unrelated_events():
    harness = _FakePviHarness()
    api = harness.build_api()
    forwarded: list[tuple[int, str]] = []

    class _FakeConnection:
        _linkIDs = {999: object()}

        def _getObjectAndCall(self, link_id, method_name, *args):
            forwarded.append((int(link_id), method_name))
            # Consume the response as pvipy would
            api.PviXReadResponse(1, args[0], None, 0)

    ref = VariableRef(name="x", scope="global")
    var = _FakePviVariable("x", 301)
    items = [(ref, var, ("x", "i32", True, True))]

    orig_req = api.PviXReadRequest

    def submit_with_interleaved_event(h_pvi, link_id, n_access, h_res_msg, res_msg_no, res_param):
        rc = orig_req(h_pvi, link_id, n_access, h_res_msg, res_msg_no, res_param)
        # Unrelated POBJ_EVENT_DATA (tag=0, link_id=999) arrives before our response.
        harness.enqueue_response(tag=0, link_id=999, payload=b"\x01\x00\x00\x00", n_type=11)
        harness.enqueue_response(tag=int(res_param), link_id=301, payload=struct.pack("<i", 77), n_type=11)
        return rc

    api.PviXReadRequest = submit_with_interleaved_event

    results = read_many_async(
        h_pvi=1,
        connection=_FakeConnection(),
        items=items,
        target_name="arsim",
        timeout_s=1.0,
        poll_sleep_s=0.0,
        c_api=api,
    )

    assert forwarded == [(999, "_eventData")]
    assert results[0]["ok"] is True and results[0]["value"] == 77


def test_batch_mode_env_serial_fallback(monkeypatch):
    monkeypatch.setenv("BR_PLC_PVI_BATCH_MODE", "serial")
    assert get_batch_read_mode() == "serial"

    target = PviTarget(name="arsim", ip="127.0.0.1", role="arsim")
    worker = PviWorker(target)

    class _FakeConn:
        _hPvi = 1

    worker._connection = _FakeConn()
    v1 = _FakePviVariable("a", 1)
    v1._value = 123
    ref = VariableRef(name="a", scope="global")
    worker._variables[ref.key] = v1
    worker._var_meta_cache[ref.key] = ("a", "i32", True, True)

    called_async = False

    def fail_if_async(*args, **kwargs):
        nonlocal called_async
        called_async = True
        raise AssertionError("async path must not run when BR_PLC_PVI_BATCH_MODE=serial")

    monkeypatch.setattr("br_plc_toolchain.backends.pvi.worker.read_many_async", fail_if_async)

    res = worker._read_many([ref])
    assert res["ok"] is True
    assert res["results"][0]["value"] == 123
    assert v1.serial_reads == 1
    assert called_async is False
