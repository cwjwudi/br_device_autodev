"""ctypes bindings and constants for PviCom64.dll / Pvi6Com64.dll."""

from __future__ import annotations

import ctypes
import os
from pathlib import Path

from br_plc_toolchain.errors import PlcError

DWORD = ctypes.c_uint32
LONG = ctypes.c_int32
INT = ctypes.c_int32
WPARAM = ctypes.c_uint64
LPARAM = ctypes.c_int64
LPCSTR = ctypes.c_char_p
LPVOID = ctypes.c_void_p
HANDLE = ctypes.c_void_p

# Object types
POBJ_PVI = 0
POBJ_LINE = 1
POBJ_DEVICE = 2
POBJ_STATION = 3
POBJ_CPU = 4
POBJ_MODULE = 5
POBJ_TASK = 6
POBJ_PVAR = 7

# Polling mode
PVI_HMSG_NIL = 1
SET_PVIFUNCTION = 0xFFFFFFFC

# Access types
POBJ_ACC_VERSION = 2
POBJ_ACC_LIST = 6
POBJ_ACC_LIST_EXTERN = 7
POBJ_ACC_DATA = 11
POBJ_ACC_STATUS = 12
POBJ_ACC_TYPE = 13
POBJ_ACC_TYPE_EXTERN = 14
POBJ_ACC_REFRESH = 15
POBJ_ACC_TYPE_INTERN = 19
POBJ_ACC_LIST_TASK = 35
POBJ_ACC_LIST_PVAR = 36
POBJ_ACC_CPU_INFO = 50
POBJ_ACC_CANCEL = 128

# Event types
POBJ_EVENT_ERROR = 3
POBJ_EVENT_CONNECT = 10
POBJ_EVENT_DATA = 11
POBJ_EVENT_STATUS = 12
POBJ_EVENT_DATAFORM = 13
POBJ_EVENT_PROCEEDING = 128
POBJ_EVENT_PVI_CONNECT = 240
POBJ_EVENT_PVI_DISCONN = 241
POBJ_EVENT_PVI_ARRANGE = 242

PVI_ERROR_TEXTS: dict[int, str] = {
    4808: "No connection to PLC available",
    4813: "Identification error (object/variable not found on PLC)",
    11020: "Unable to establish ANSL communication connection",
    11021: "ANSL communication timeout",
    11022: "ANSL connection aborted/reset",
    11033: "Variable/object does not exist on PLC",
    12002: "Object name already exists",
    12004: "Undefined object handle (LinkID)",
    12008: "Syntax error in connection description",
    12009: "Illegal object hierarchy",
    12012: "Illegal data length",
    12034: "Write-protected object",
    12040: "Connection aborted",
    12045: "Invalid instance handle (client)",
    12050: "PVI Manager not started",
    12054: "Illegal response data",
    12055: "No response data found",
    12058: "Unsupported access mode",
    12059: "Communication timeout (application / PVI Manager)",
    12060: "Process timeout (request/response)",
}


class T_RESPONSE_INFO(ctypes.Structure):
    _fields_ = [
        ("LinkID", DWORD),
        ("nMode", DWORD),
        ("nType", DWORD),
        ("ErrCode", DWORD),
        ("Status", DWORD),
    ]


def pvi_error(code: int, context: str = "") -> PlcError:
    desc = PVI_ERROR_TEXTS.get(code, f"PVI error {code}")
    prefix = f"{context}: " if context else ""
    msg = f"{prefix}[{code}] {desc}"
    if code in (4813, 11033):
        return PlcError("VAR_NOT_FOUND", msg)
    if code == 12050:
        return PlcError("PVI_UNREACHABLE", msg, hint="Start PviMan.exe / Pvi6Man.exe and retry")
    if code in (11021, 12059, 12060):
        return PlcError("PVI_TIMEOUT", msg)
    if code in (4808, 11020, 11022, 12040):
        return PlcError("PVI_UNREACHABLE", msg)
    return PlcError("PVI_ERROR", msg)


def load_pvi_dll(pvi_bin: str | Path, dll_path: str | Path) -> ctypes.WinDLL:
    os.add_dll_directory(str(pvi_bin))
    dll = ctypes.WinDLL(str(dll_path))

    dll.PviXInitialize.argtypes = [ctypes.POINTER(DWORD), INT, INT, LPCSTR, LPVOID]
    dll.PviXInitialize.restype = INT
    dll.PviXDeinitialize.argtypes = [DWORD]
    dll.PviXDeinitialize.restype = INT
    dll.PviXSetGlobEventMsg.argtypes = [DWORD, DWORD, LPVOID, DWORD, LPARAM]
    dll.PviXSetGlobEventMsg.restype = INT
    dll.PviXCreate.argtypes = [
        DWORD, ctypes.POINTER(DWORD), LPCSTR, DWORD, LPCSTR, LPVOID, DWORD, LPARAM, LPCSTR
    ]
    dll.PviXCreate.restype = INT
    dll.PviXUnlink.argtypes = [DWORD, DWORD]
    dll.PviXUnlink.restype = INT
    dll.PviXRead.argtypes = [DWORD, DWORD, DWORD, LPVOID, LONG, LPVOID, LONG]
    dll.PviXRead.restype = INT
    dll.PviXReadRequest.argtypes = [DWORD, DWORD, DWORD, LPVOID, DWORD, LPARAM]
    dll.PviXReadRequest.restype = INT
    dll.PviXWrite.argtypes = [DWORD, DWORD, DWORD, LPVOID, LONG, LPVOID, LONG]
    dll.PviXWrite.restype = INT
    dll.PviXGetNextResponse.argtypes = [
        DWORD, ctypes.POINTER(WPARAM), ctypes.POINTER(LPARAM), ctypes.POINTER(LPVOID), HANDLE
    ]
    dll.PviXGetNextResponse.restype = INT
    dll.PviXGetResponseInfo.argtypes = [
        DWORD, WPARAM, ctypes.POINTER(LPARAM), ctypes.POINTER(DWORD), ctypes.POINTER(T_RESPONSE_INFO), DWORD
    ]
    dll.PviXGetResponseInfo.restype = INT
    dll.PviXReadResponse.argtypes = [DWORD, WPARAM, LPVOID, LONG]
    dll.PviXReadResponse.restype = INT
    return dll
