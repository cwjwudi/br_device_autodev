"""PVI type-string parsing, binary encode/decode, and struct leaf expansion."""

from __future__ import annotations

import itertools
import json
import re
import struct
from dataclasses import dataclass, field
from typing import Any

from br_plc_toolchain.errors import PlcError

_TOP_RE = re.compile(r"([A-Z]{2}=[\w,;\-]+)|(\{[^}]+\})")
_MEM_RE = re.compile(r"(\.[\w.]+)|([A-Z]{2}=[\w,;\-]+)")
_ARR_DIM_RE = re.compile(r"a,(-?\d+),(-?\d+)")

_SCALAR_FMT: dict[str, tuple[str, int, int | None, int | None]] = {
    "boolean": ("<?", 1, None, None),
    "i8": ("<b", 1, -128, 127),
    "i16": ("<h", 2, -32768, 32767),
    "i32": ("<l", 4, -(2**31), 2**31 - 1),
    "i64": ("<q", 8, -(2**63), 2**63 - 1),
    "u8": ("<B", 1, 0, 255),
    "u16": ("<H", 2, 0, 65535),
    "u32": ("<L", 4, 0, 2**32 - 1),
    "u64": ("<Q", 8, 0, 2**64 - 1),
    "f32": ("<f", 4, None, None),
    "f64": ("<d", 8, None, None),
    "time": ("<l", 4, -(2**31), 2**31 - 1),
    "dt": ("<L", 4, 0, 2**32 - 1),
    "date": ("<L", 4, 0, 2**32 - 1),
    "tod": ("<L", 4, 0, 2**32 - 1),
}


@dataclass(frozen=True)
class MemberInfo:
    path: str  # starts with "."
    vt: str
    vl: int
    vn: int
    dims: tuple[tuple[int, int], ...] = ()


@dataclass(frozen=True)
class TypeInfo:
    vt: str
    vl: int
    vn: int
    at: str = "rw"
    sn: str = ""
    vs: str = ""
    dims: tuple[tuple[int, int], ...] = ()
    members: tuple[MemberInfo, ...] = field(default_factory=tuple)

    @property
    def data_size(self) -> int:
        return max(self.vl * self.vn, 1)

    @property
    def writable(self) -> bool:
        return "w" in self.at.lower()

    @property
    def is_array(self) -> bool:
        return bool(self.dims) or self.vn > 1


def _parse_dims(vs: str, vn: int) -> tuple[tuple[int, int], ...]:
    dims = tuple((int(lo), int(hi)) for lo, hi in _ARR_DIM_RE.findall(vs))
    if not dims and vn > 1:
        return ((0, vn - 1),)
    return dims


def parse_type_string(ext_str: str, intern_str: str | None = None) -> TypeInfo:
    kv: dict[str, str] = {}
    members: list[MemberInfo] = []
    for m in _TOP_RE.finditer(ext_str):
        if m.group(1):
            k, v = m.group(1).split("=", 1)
            kv[k] = v
        elif m.group(2):
            body = m.group(2)[1:-1]
            mpath = ""
            mkv: dict[str, str] = {}
            for mm in _MEM_RE.finditer(body):
                if mm.group(1):
                    mpath = mm.group(1)
                elif mm.group(2):
                    mk, mv = mm.group(2).split("=", 1)
                    mkv[mk] = mv
            if mpath:
                mvn = int(mkv.get("VN", "1"))
                members.append(
                    MemberInfo(
                        path=mpath,
                        vt=mkv.get("VT", ""),
                        vl=int(mkv.get("VL", "0")),
                        vn=mvn,
                        dims=_parse_dims(mkv.get("VS", ""), mvn),
                    )
                )

    vl = int(kv.get("VL", "0"))
    vn = int(kv.get("VN", "1"))
    if intern_str:
        ikv: dict[str, str] = {}
        for m in _TOP_RE.finditer(intern_str):
            if m.group(1):
                k, v = m.group(1).split("=", 1)
                ikv[k] = v
        if "VL" in ikv:
            vl = int(ikv["VL"])
        if "VN" in ikv:
            vn = int(ikv["VN"])

    vs = kv.get("VS", "")
    return TypeInfo(
        vt=kv.get("VT", ""),
        vl=vl,
        vn=vn,
        at=kv.get("AT", "rw"),
        sn=kv.get("SN", ""),
        vs=vs,
        dims=_parse_dims(vs, vn),
        members=tuple(members),
    )


def _dim_indices(dims: tuple[tuple[int, int], ...]) -> list[str]:
    ranges = [range(lo, hi + 1) for lo, hi in dims]
    return ["[" + ",".join(str(x) for x in combo) + "]" for combo in itertools.product(*ranges)]


def expand_leaves(var_name: str, type_info: TypeInfo, max_leaves: int = 256) -> list[str]:
    if type_info.vt != "struct" or not type_info.members:
        return [var_name]

    struct_arr_dims: dict[str, tuple[tuple[int, int], ...]] = {}
    leaf_paths: list[str] = []
    root_prefixes = [f"{var_name}{idx}" for idx in _dim_indices(type_info.dims)] if type_info.dims else [var_name]

    for mem in type_info.members:
        if mem.vt == "struct":
            if mem.dims:
                struct_arr_dims[mem.path] = mem.dims
            continue
        parts = mem.path.lstrip(".").split(".")
        seg_choices: list[list[str]] = []
        prefix = ""
        for i, part in enumerate(parts):
            prefix = f"{prefix}.{part}"
            if i < len(parts) - 1 and prefix in struct_arr_dims:
                seg_choices.append([f".{part}{idx}" for idx in _dim_indices(struct_arr_dims[prefix])])
            else:
                seg_choices.append([f".{part}"])
        for rp in root_prefixes:
            for combo in itertools.product(*seg_choices):
                leaf_paths.append(rp + "".join(combo))
                if len(leaf_paths) > max_leaves:
                    raise PlcError("USAGE", f"Struct expansion for '{var_name}' exceeds limit of {max_leaves} leaves")
    return leaf_paths


def _decode_one(vt: str, raw: bytes) -> Any:
    if vt == "string":
        b = raw.split(b"\x00", 1)[0]
        try:
            return b.decode("utf-8")
        except UnicodeDecodeError:
            return b.decode("mbcs", errors="replace")
    if vt == "wstring":
        even = raw[: len(raw) - (len(raw) % 2)]
        text = even.decode("utf-16-le", errors="replace")
        return text.split("\x00", 1)[0]
    spec = _SCALAR_FMT.get(vt)
    if spec is None:
        return raw.hex()
    fmt, size, _, _ = spec
    if len(raw) < size:
        return raw.hex()
    val = struct.unpack(fmt, raw[:size])[0]
    if vt == "f32":
        return float(f"{val:.7g}")
    return val


def decode_value(type_info: TypeInfo, raw: bytes) -> Any:
    if type_info.vn > 1:
        step = type_info.vl
        return [_decode_one(type_info.vt, raw[i * step : (i + 1) * step]) for i in range(type_info.vn)]
    return _decode_one(type_info.vt, raw[: type_info.vl] if type_info.vl else raw)


def parse_cli_value(raw_str: str) -> Any:
    try:
        return json.loads(raw_str)
    except (json.JSONDecodeError, ValueError):
        return raw_str


def _encode_one(vt: str, vl: int, val: Any) -> bytes:
    if vt == "struct":
        raise PlcError("STRUCT_WRITE_UNSUPPORTED", "Writing whole structs is not supported; write leaf members instead")
    if vt == "boolean":
        if isinstance(val, bool):
            b = val
        elif isinstance(val, int) and val in (0, 1):
            b = bool(val)
        elif isinstance(val, str) and val.strip().lower() in ("true", "false", "1", "0"):
            b = val.strip().lower() in ("true", "1")
        else:
            raise PlcError("VALUE_INVALID", f"Invalid boolean value: {val!r}")
        return struct.pack("<?", b)
    if vt == "string":
        enc = str(val).encode("utf-8")
        if len(enc) >= vl:
            raise PlcError("VALUE_INVALID", f"String length {len(enc)} exceeds max {vl - 1} bytes (VL={vl})")
        return enc + b"\x00" * (vl - len(enc))
    if vt == "wstring":
        enc = str(val).encode("utf-16-le")
        if len(enc) + 2 > vl:
            raise PlcError("VALUE_INVALID", f"WString byte length {len(enc)} exceeds max {vl - 2} bytes (VL={vl})")
        return enc + b"\x00" * (vl - len(enc))

    spec = _SCALAR_FMT.get(vt)
    if spec is None:
        raise PlcError("VALUE_INVALID", f"Unsupported write type '{vt}'")
    fmt, _, lo, hi = spec
    if vt in ("f32", "f64"):
        if isinstance(val, bool):
            raise PlcError("VALUE_INVALID", f"Boolean is not valid for float type '{vt}'")
        try:
            fval = float(val)
        except (TypeError, ValueError) as exc:
            raise PlcError("VALUE_INVALID", f"Invalid float value for '{vt}': {val!r}") from exc
        return struct.pack(fmt, fval)

    # Integer / time / date / tod
    if isinstance(val, bool):
        raise PlcError("VALUE_INVALID", f"Boolean is not valid for integer type '{vt}'")
    if isinstance(val, float):
        if not val.is_integer():
            raise PlcError("VALUE_INVALID", f"Non-integer float {val!r} for '{vt}'")
        ival = int(val)
    elif isinstance(val, int):
        ival = val
    elif isinstance(val, str):
        s = val.strip()
        if not re.fullmatch(r"[+-]?\d+", s):
            raise PlcError("VALUE_INVALID", f"Invalid integer string for '{vt}': {val!r}")
        ival = int(s)
    else:
        raise PlcError("VALUE_INVALID", f"Invalid integer value for '{vt}': {val!r}")

    if (lo is not None and ival < lo) or (hi is not None and ival > hi):
        raise PlcError("VALUE_INVALID", f"Value {ival} out of range [{lo}, {hi}] for '{vt}'")
    return struct.pack(fmt, ival)


def encode_value(type_info: TypeInfo, value: Any) -> bytes:
    if type_info.vt == "struct":
        raise PlcError("STRUCT_WRITE_UNSUPPORTED", "Writing whole structs is not supported; write leaf members instead")
    if type_info.vn > 1:
        if not isinstance(value, list) or len(value) != type_info.vn:
            raise PlcError("VALUE_INVALID", f"Expected list of length {type_info.vn}, got {value!r}")
        return b"".join(_encode_one(type_info.vt, type_info.vl, elem) for elem in value)
    return _encode_one(type_info.vt, type_info.vl, value)
