"""Direct PVI C-API asynchronous concurrent batch reader.

Bypasses pvipy's synchronous ``Variable.value`` (blocking ``PviXRead`` per variable)
by submitting all ``PviXReadRequest(..., POBJ_ACC_DATA, ...)`` calls concurrently
and draining responses via ``PviXGetNextResponse`` / ``PviXReadResponse``.
"""

from __future__ import annotations

import ctypes
import logging
import os
import threading
import time
from ctypes import byref, create_string_buffer, sizeof, wintypes
from dataclasses import dataclass
from typing import Any

from .models import VariableRef
from .values import json_safe

LOG = logging.getLogger(__name__)

# PVI transport-level error codes that invalidate the current connection/worker.
TRANSPORT_ERROR_CODES: frozenset[int] = frozenset({12004, 12059, 12060, 11021})

_TAG_LOCK = threading.Lock()
_TAG_COUNTER = 0x100000


class _Win32Event:
    """Thin RAII wrapper around a Windows auto-reset Event handle for PVI wakeups."""

    def __init__(self) -> None:
        self.handle: Any = None
        self._kernel32: Any = None
        if os.name == "nt":
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateEventW.argtypes = [
                wintypes.LPVOID,
                wintypes.BOOL,
                wintypes.BOOL,
                wintypes.LPCWSTR,
            ]
            k32.CreateEventW.restype = wintypes.HANDLE
            k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            k32.WaitForSingleObject.restype = wintypes.DWORD
            k32.SetEvent.argtypes = [wintypes.HANDLE]
            k32.SetEvent.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.CloseHandle.restype = wintypes.BOOL
            h = k32.CreateEventW(None, False, False, None)
            if h:
                self._kernel32 = k32
                self.handle = h

    @property
    def valid(self) -> bool:
        return bool(self.handle)

    def set(self) -> None:
        if self.handle and self._kernel32 is not None:
            self._kernel32.SetEvent(self.handle)

    def wait(self, timeout_ms: int) -> bool:
        """Wait up to ``timeout_ms``; return True if signaled (WAIT_OBJECT_0)."""
        if not self.handle or self._kernel32 is None:
            return False
        rc = int(self._kernel32.WaitForSingleObject(self.handle, max(0, int(timeout_ms))))
        return rc == 0

    def close(self) -> None:
        h = self.handle
        if h and self._kernel32 is not None:
            self.handle = None
            try:
                self._kernel32.CloseHandle(h)
            except Exception:
                pass

    def __enter__(self) -> "_Win32Event":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def _next_request_tag() -> int:
    global _TAG_COUNTER
    with _TAG_LOCK:
        _TAG_COUNTER += 1
        if _TAG_COUNTER > 0x7FFFFFF0:
            _TAG_COUNTER = 0x100001
        return _TAG_COUNTER


def get_batch_read_mode() -> str:
    """Return the configured batch read mode ('async' or 'serial')."""
    raw = os.environ.get("BR_PLC_PVI_BATCH_MODE", "async").strip().lower()
    if raw == "serial":
        return "serial"
    return "async"


class PviBatchTransportError(RuntimeError):
    """Raised when an async batch read hits a transport error or timeout."""

    def __init__(self, message: str, *, error_code: int | None = None):
        super().__init__(message)
        self.error_code = error_code


@dataclass(slots=True)
class PviCApi:
    """Injectable wrapper around pvipy's PVI C-API exports."""

    PviXReadRequest: Any
    PviXGetNextResponse: Any
    PviXGetResponseInfo: Any
    PviXReadResponse: Any
    PviXWrite: Any
    T_RESPONSE_INFO: Any
    POBJ_ACC_DATA: int
    POBJ_ACC_CANCEL: int
    PVI_HMSG_NIL: int
    SET_PVIFUNCTION: int
    POBJ_EVENT_PVI_CONNECT: int = 240
    POBJ_EVENT_PVI_DISCONN: int = 241
    POBJ_EVENT_PVI_ARRANGE: int = 242
    POBJ_EVENT_ERROR: int = 3
    POBJ_EVENT_DATA: int = 11
    POBJ_EVENT_STATUS: int = 12
    POBJ_ACC_STATUS: int = 12
    POBJ_ACC_TYPE: int = 13
    POBJ_EVENT_PROCEEDING: int = 128
    POBJ_ACC_UPLOAD_STM: int = 23
    POBJ_ACC_DOWNLOAD_STM: int = 24
    POBJ_ACC_LN_XML_LOGM_DATA: int = 171
    POBJ_ACC_MOD_DATA: int = 21


def load_default_pvi_c_api() -> PviCApi:
    """Load the live PVI C-API bindings from ``pvi.pvi_objects.include``."""
    from pvi.pvi_objects import include as inc

    return PviCApi(
        PviXReadRequest=inc.PviXReadRequest,
        PviXGetNextResponse=inc.PviXGetNextResponse,
        PviXGetResponseInfo=inc.PviXGetResponseInfo,
        PviXReadResponse=inc.PviXReadResponse,
        PviXWrite=inc.PviXWrite,
        T_RESPONSE_INFO=inc.T_RESPONSE_INFO,
        POBJ_ACC_DATA=int(inc.POBJ_ACC_DATA),
        POBJ_ACC_CANCEL=int(inc.POBJ_ACC_CANCEL),
        PVI_HMSG_NIL=int(inc.PVI_HMSG_NIL),
        SET_PVIFUNCTION=int(inc.SET_PVIFUNCTION),
        POBJ_EVENT_PVI_CONNECT=int(getattr(inc, "POBJ_EVENT_PVI_CONNECT", 240)),
        POBJ_EVENT_PVI_DISCONN=int(getattr(inc, "POBJ_EVENT_PVI_DISCONN", 241)),
        POBJ_EVENT_PVI_ARRANGE=int(getattr(inc, "POBJ_EVENT_PVI_ARRANGE", 242)),
        POBJ_EVENT_ERROR=int(getattr(inc, "POBJ_EVENT_ERROR", 3)),
        POBJ_EVENT_DATA=int(getattr(inc, "POBJ_EVENT_DATA", 11)),
        POBJ_EVENT_STATUS=int(getattr(inc, "POBJ_EVENT_STATUS", 12)),
        POBJ_ACC_STATUS=int(getattr(inc, "POBJ_ACC_STATUS", 12)),
        POBJ_ACC_TYPE=int(getattr(inc, "POBJ_ACC_TYPE", 13)),
        POBJ_EVENT_PROCEEDING=int(getattr(inc, "POBJ_EVENT_PROCEEDING", 128)),
        POBJ_ACC_UPLOAD_STM=int(getattr(inc, "POBJ_ACC_UPLOAD_STM", 23)),
        POBJ_ACC_DOWNLOAD_STM=int(getattr(inc, "POBJ_ACC_DOWNLOAD_STM", 24)),
        POBJ_ACC_LN_XML_LOGM_DATA=int(getattr(inc, "POBJ_ACC_LN_XML_LOGM_DATA", 171)),
        POBJ_ACC_MOD_DATA=int(getattr(inc, "POBJ_ACC_MOD_DATA", 21)),
    )


def _cancel_pending(
    h_pvi: Any,
    pending: dict[int, tuple[int, VariableRef, Any, tuple[str, Any, bool, bool]]],
    c_api: PviCApi,
) -> None:
    """Issue POBJ_ACC_CANCEL for every link still awaiting an async response."""
    cancelled_links: set[int] = set()
    for _idx, _ref, variable, _meta in pending.values():
        link_id = int(getattr(variable, "_linkID", 0) or 0)
        if not link_id or link_id in cancelled_links:
            continue
        cancelled_links.add(link_id)
        try:
            c_api.PviXWrite(h_pvi, link_id, c_api.POBJ_ACC_CANCEL, None, 0, None, 0)
        except Exception:
            LOG.debug("Failed to cancel pending PVI read on linkID=%s", link_id, exc_info=True)


def dispatch_pvi_event(
    connection: Any,
    h_pvi: Any,
    c_api: PviCApi,
    w_param: Any,
    response_info: Any,
    data_len: int,
) -> None:
    """Forward an unrelated PVI response/event to pvipy's Connection handlers."""
    if connection is None:
        c_api.PviXReadResponse(h_pvi, w_param, None, 0)
        return

    n_type = int(response_info.nType)
    link_id = int(response_info.LinkID)
    try:
        if n_type == c_api.POBJ_EVENT_PVI_CONNECT:
            connection._eventPviConnect(w_param, response_info)
        elif n_type == c_api.POBJ_EVENT_PVI_DISCONN:
            connection._eventPviDisconnect(w_param, response_info)
        elif n_type == c_api.POBJ_EVENT_PVI_ARRANGE:
            connection._eventPviArrange(w_param, response_info)
        elif n_type == c_api.POBJ_ACC_TYPE:
            connection._getObjectAndCall(link_id, "_eventDataType", w_param, response_info)
        elif n_type == c_api.POBJ_EVENT_DATA:
            if link_id in getattr(connection, "_linkIDs", {}):
                connection._getObjectAndCall(link_id, "_eventData", w_param, response_info)
            else:
                c_api.PviXReadResponse(h_pvi, w_param, None, 0)
        elif n_type == c_api.POBJ_ACC_UPLOAD_STM:
            connection._getObjectAndCall(link_id, "_eventUploadStream", w_param, response_info, data_len)
        elif n_type == c_api.POBJ_ACC_DOWNLOAD_STM:
            connection._getObjectAndCall(link_id, "_eventDownloadStream", w_param, response_info)
        elif n_type in (c_api.POBJ_EVENT_STATUS, c_api.POBJ_ACC_STATUS):
            connection._getObjectAndCall(link_id, "_eventStatus", w_param, response_info)
        elif n_type == c_api.POBJ_EVENT_PROCEEDING:
            connection._getObjectAndCall(link_id, "_eventProceeding", w_param, response_info)
        elif n_type == c_api.POBJ_ACC_LN_XML_LOGM_DATA:
            connection._getObjectAndCall(link_id, "_eventUploadLogData", w_param, response_info, data_len)
        elif n_type == c_api.POBJ_ACC_MOD_DATA:
            connection._getObjectAndCall(link_id, "_eventUploadModData", w_param, response_info, data_len)
        elif n_type == c_api.POBJ_EVENT_ERROR:
            if link_id in getattr(connection, "_linkIDs", {}):
                connection._getObjectAndCall(link_id, "_eventError", w_param, response_info)
            else:
                c_api.PviXReadResponse(h_pvi, w_param, None, 0)
        else:
            connection._eventOther(w_param, response_info)
    except Exception:
        LOG.debug("Ignoring exception while forwarding unrelated PVI event nType=%s linkID=%s", n_type, link_id, exc_info=True)
        try:
            c_api.PviXReadResponse(h_pvi, w_param, None, 0)
        except Exception:
            pass


def drain_pvi_events(
    connection: Any,
    *,
    max_events: int = 256,
    c_api: PviCApi | None = None,
) -> int:
    """Drain up to ``max_events`` queued PVI events/responses without blocking.

    ``pvipy.Connection.doEvents()`` processes only a single queued message per
    call, which causes queue backlogs under high-frequency ``RF > 0`` cyclic
    push.  This helper drains the queue in a bounded loop and falls back to a
    single ``connection.doEvents()`` for mock/fake connections.
    """
    if connection is None:
        return 0
    h_pvi = getattr(connection, "_hPvi", None)
    if h_pvi is None:
        connection.doEvents()
        return 1

    try:
        api = c_api or load_default_pvi_c_api()
    except Exception:
        connection.doEvents()
        return 1

    w_param = ctypes.c_uint64(0)
    l_param = ctypes.c_int64(0)
    h_msg = ctypes.c_void_p(0)
    data_len = wintypes.DWORD(0)
    processed = 0
    limit = max(1, int(max_events))

    while processed < limit:
        w_param.value = 0
        l_param.value = 0
        h_msg.value = 0
        api.PviXGetNextResponse(h_pvi, byref(w_param), byref(l_param), byref(h_msg), None)
        if not w_param.value:
            break
        data_len.value = 0
        response_info = api.T_RESPONSE_INFO()
        api.PviXGetResponseInfo(
            h_pvi,
            w_param,
            None,
            byref(data_len),
            byref(response_info),
            sizeof(response_info),
        )
        dispatch_pvi_event(connection, h_pvi, api, w_param, response_info, int(data_len.value))
        processed += 1

    return processed


def _make_ok_entry(
    target_name: str,
    ref: VariableRef,
    meta: tuple[str, Any, bool, bool],
    raw_value: Any,
) -> dict[str, Any]:
    pvi_path, data_type, readable, writable = meta
    safe_value = (
        raw_value
        if isinstance(raw_value, (int, float, bool, str)) or raw_value is None
        else json_safe(raw_value)
    )
    return {
        "ok": True,
        "target": target_name,
        "scope": ref.scope,
        "task": ref.task,
        "name": ref.name,
        "variable": ref.canonical,
        "pvi_path": pvi_path,
        "data_type": data_type,
        "value": safe_value,
        "readable": readable,
        "writable": writable,
    }


def _make_error_entry(ref: VariableRef, error: str) -> dict[str, Any]:
    return {
        "ok": False,
        "scope": ref.scope,
        "task": ref.task,
        "name": ref.name,
        "variable": ref.canonical,
        "error": error,
    }


def read_many_async(
    *,
    h_pvi: Any,
    connection: Any,
    items: list[tuple[VariableRef, Any, tuple[str, Any, bool, bool]]],
    target_name: str,
    timeout_s: float = 5.0,
    poll_sleep_s: float = 0.0005,
    use_kernel_event: bool = True,
    wait_event: Any = None,
    c_api: PviCApi | None = None,
) -> list[dict[str, Any]]:
    """Concurrently read multiple linked PVI variables in one round-trip wave.

    Parameters
    ----------
    h_pvi:
        PVI connection handle (``DWORD``).
    connection:
        ``pvipy.Connection`` instance used to forward unrelated events that
        arrive while draining batch responses.
    items:
        Ordered list of ``(ref, variable, meta)`` where ``meta`` is
        ``(pvi_path, data_type, readable, writable)``.
    target_name:
        Logical target name included in returned entries.
    timeout_s:
        Maximum total time to wait for all pending responses before cancelling.
    poll_sleep_s:
        Fallback sleep between empty ``PviXGetNextResponse`` polls when kernel
        event notification is unavailable.
    use_kernel_event:
        When True on Windows with live PVI C-API, pass a Win32 auto-reset
        ``hEvent`` to ``PviXGetNextResponse`` and block on
        ``WaitForSingleObject`` instead of sleeping on the 15.625 ms tick.
    wait_event:
        Optional injectable event object (with ``.handle`` and ``.wait(ms)``)
        for unit testing kernel-event wakeup behavior.
    c_api:
        Optional injected ``PviCApi`` for unit testing / fault injection.
    """
    if not items:
        return []

    api = c_api or load_default_pvi_c_api()
    results: list[dict[str, Any] | None] = [None] * len(items)
    pending: dict[int, tuple[int, VariableRef, Any, tuple[str, Any, bool, bool]]] = {}

    # Phase 1: submit all non-blocking PviXReadRequest calls.
    for idx, (ref, variable, meta) in enumerate(items):
        link_id = int(getattr(variable, "_linkID", 0) or 0)
        if not link_id:
            results[idx] = _make_error_entry(ref, f"Variable {ref.canonical!r} has no active PVI LinkID")
            continue
        tag = _next_request_tag()
        rc = int(
            api.PviXReadRequest(
                h_pvi,
                link_id,
                api.POBJ_ACC_DATA,
                api.PVI_HMSG_NIL,
                api.SET_PVIFUNCTION,
                tag,
            )
        )
        if rc == 0:
            pending[tag] = (idx, ref, variable, meta)
        elif rc in TRANSPORT_ERROR_CODES:
            _cancel_pending(h_pvi, pending, api)
            raise PviBatchTransportError(
                f"Pvi-Error {rc}: PviXReadRequest transport error for {ref.canonical}",
                error_code=rc,
            )
        else:
            results[idx] = _make_error_entry(ref, f"Pvi-Error {rc}: PviXReadRequest failed for {ref.canonical}")

    # Phase 2: drain responses until all tags complete or timeout expires.
    deadline = time.perf_counter() + max(0.05, float(timeout_s))
    w_param = ctypes.c_uint64(0)
    l_param = ctypes.c_int64(0)
    h_msg = ctypes.c_void_p(0)
    data_len = wintypes.DWORD(0)

    owns_event = False
    active_event = wait_event
    if active_event is None and use_kernel_event and c_api is None and os.name == "nt":
        ev = _Win32Event()
        if ev.valid:
            active_event = ev
            owns_event = True

    event_handle = getattr(active_event, "handle", None) if active_event is not None else None

    try:
        while pending:
            drained_any = False
            while pending:
                w_param.value = 0
                l_param.value = 0
                h_msg.value = 0
                api.PviXGetNextResponse(h_pvi, byref(w_param), byref(l_param), byref(h_msg), event_handle)
                if not w_param.value:
                    break
                drained_any = True
                data_len.value = 0
                response_info = api.T_RESPONSE_INFO()
                api.PviXGetResponseInfo(
                    h_pvi,
                    w_param,
                    None,
                    byref(data_len),
                    byref(response_info),
                    sizeof(response_info),
                )
                tag = int(l_param.value)
                if int(response_info.nType) == api.POBJ_ACC_DATA and tag in pending:
                    idx, ref, variable, meta = pending.pop(tag)
                    err_code = int(response_info.ErrCode)
                    if err_code != 0:
                        api.PviXReadResponse(h_pvi, w_param, None, 0)
                        if err_code in TRANSPORT_ERROR_CODES:
                            _cancel_pending(h_pvi, pending, api)
                            raise PviBatchTransportError(
                                f"Pvi-Error {err_code}: async batch read failed for {ref.canonical}",
                                error_code=err_code,
                            )
                        results[idx] = _make_error_entry(
                            ref, f"Pvi-Error {err_code}: failed to read {ref.canonical}"
                        )
                        continue

                    try:
                        expected_size = int(variable._type_description.get_buffer_size())
                    except Exception as exc:
                        api.PviXReadResponse(h_pvi, w_param, None, 0)
                        results[idx] = _make_error_entry(ref, f"Failed to resolve buffer size: {exc}")
                        continue

                    buf_size = max(expected_size, int(data_len.value), 1)
                    buf = create_string_buffer(buf_size)
                    rc = int(api.PviXReadResponse(h_pvi, w_param, byref(buf), sizeof(buf)))
                    if rc != 0:
                        if rc in TRANSPORT_ERROR_CODES:
                            _cancel_pending(h_pvi, pending, api)
                            raise PviBatchTransportError(
                                f"Pvi-Error {rc}: PviXReadResponse transport error for {ref.canonical}",
                                error_code=rc,
                            )
                        results[idx] = _make_error_entry(
                            ref, f"Pvi-Error {rc}: PviXReadResponse failed for {ref.canonical}"
                        )
                        continue

                    try:
                        raw_value = variable._readValueFromBuffer(bytes(buf)[:expected_size])
                        variable._value = raw_value
                        results[idx] = _make_ok_entry(target_name, ref, meta, raw_value)
                    except Exception as exc:
                        results[idx] = _make_error_entry(ref, f"Failed to decode PVI value: {exc}")
                else:
                    dispatch_pvi_event(connection, h_pvi, api, w_param, response_info, int(data_len.value))

            if not pending:
                break
            remaining_s = deadline - time.perf_counter()
            if remaining_s <= 0:
                remaining_count = len(pending)
                _cancel_pending(h_pvi, pending, api)
                raise PviBatchTransportError(
                    f"PVI_OPERATION_TIMEOUT: async batch read timed out after {timeout_s:.2f}s "
                    f"with {remaining_count} pending response(s)"
                )
            if not drained_any:
                if active_event is not None:
                    wait_ms = max(1, min(50, int(remaining_s * 1000)))
                    active_event.wait(wait_ms)
                elif poll_sleep_s > 0:
                    time.sleep(poll_sleep_s)
    finally:
        if owns_event and active_event is not None:
            active_event.close()

    return [
        entry if entry is not None else _make_error_entry(items[i][0], "Missing PVI batch read response")
        for i, entry in enumerate(results)
    ]
