"""Standalone subprocess host for a single isolated PviWorker instance.

Communicates with the parent process over newline-delimited UTF-8 JSON-RPC
frames on stdin/stdout so AS4 (PVI4) and AS6 (PVI6) targets can coexist in the
same MCP Server or Daemon process without DLL collisions.
"""

from __future__ import annotations

import importlib
import json
import os
import sys
import traceback
from dataclasses import asdict
from typing import Any

from .models import PviTarget, VariableRef
from .worker import PviWorker


def encode_rpc_value(value: Any) -> Any:
    if isinstance(value, VariableRef):
        return {
            "__pvi_type__": "VariableRef",
            "name": value.name,
            "scope": value.scope,
            "task": value.task,
        }
    if isinstance(value, PviTarget):
        return {"__pvi_type__": "PviTarget", "fields": asdict(value)}
    if isinstance(value, tuple):
        return {"__pvi_type__": "tuple", "items": [encode_rpc_value(item) for item in value]}
    if isinstance(value, list):
        return [encode_rpc_value(item) for item in value]
    if isinstance(value, dict):
        return {str(k): encode_rpc_value(v) for k, v in value.items()}
    return value


def decode_rpc_value(value: Any) -> Any:
    if isinstance(value, list):
        return [decode_rpc_value(item) for item in value]
    if isinstance(value, dict):
        tag = value.get("__pvi_type__")
        if tag == "VariableRef":
            return VariableRef(
                name=str(value["name"]),
                scope=value.get("scope", "task"),
                task=value.get("task"),
            )
        if tag == "PviTarget":
            fields = value.get("fields") or {}
            return PviTarget(**fields)
        if tag == "tuple":
            return tuple(decode_rpc_value(item) for item in (value.get("items") or []))
        return {k: decode_rpc_value(v) for k, v in value.items()}
    return value


def _load_worker_class(spec: str | None):
    if not spec:
        return PviWorker
    if ":" not in spec:
        raise ValueError(f"Invalid worker_class spec: {spec!r}")
    module_name, attr_name = spec.split(":", 1)
    module = importlib.import_module(module_name)
    obj: Any = module
    for part in attr_name.split("."):
        obj = getattr(obj, part)
    return obj


def _write_frame(stream: Any, payload: dict[str, Any]) -> None:
    raw = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    stream.write(raw)
    stream.flush()


def main() -> int:
    # Reserve the real stdout binary stream for JSON-RPC frames and redirect
    # Python stdout to stderr so stray library prints cannot corrupt framing.
    in_stream = sys.stdin.buffer
    out_stream = sys.stdout.buffer
    sys.stdout = sys.stderr

    worker: Any = None
    try:
        while True:
            raw_line = in_stream.readline()
            if not raw_line:
                break
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                request = json.loads(line)
            except json.JSONDecodeError as exc:
                _write_frame(
                    out_stream,
                    {
                        "id": None,
                        "ok": False,
                        "error_type": "ValueError",
                        "error": f"Invalid JSON-RPC request: {exc}",
                    },
                )
                continue

            req_id = request.get("id")
            op = request.get("op")
            try:
                if op == "start":
                    if worker is not None:
                        raise RuntimeError("PVI worker is already started")
                    target = decode_rpc_value(request["target"])
                    if not isinstance(target, PviTarget):
                        raise TypeError("start requires a PviTarget payload")
                    worker_cls = _load_worker_class(request.get("worker_class"))
                    worker = worker_cls(target)
                    worker.start()
                    _write_frame(
                        out_stream,
                        {
                            "id": req_id,
                            "ok": True,
                            "result": {
                                "pid": os.getpid(),
                                "pvi_family": target.pvi_family,
                                "pvi_dll_path": target.pvi_dll_path,
                            },
                        },
                    )
                elif op == "call":
                    if worker is None:
                        raise RuntimeError("PVI_CONNECTION_UNAVAILABLE: worker has not been started")
                    operation = str(request["operation"])
                    arguments = decode_rpc_value(request.get("arguments") or {})
                    result = worker.call(operation, **arguments)
                    _write_frame(
                        out_stream,
                        {
                            "id": req_id,
                            "ok": True,
                            "result": encode_rpc_value(result),
                            "dirty": bool(getattr(worker, "dirty", False)),
                        },
                    )
                elif op == "close":
                    if worker is not None:
                        try:
                            worker.close()
                        finally:
                            worker = None
                    _write_frame(out_stream, {"id": req_id, "ok": True, "result": {"closed": True}})
                    return 0
                else:
                    raise ValueError(f"Unsupported worker_main op: {op!r}")
            except BaseException as exc:
                _write_frame(
                    out_stream,
                    {
                        "id": req_id,
                        "ok": False,
                        "error_type": type(exc).__name__,
                        "error": str(exc),
                        "dirty": bool(getattr(worker, "dirty", False)) if worker is not None else True,
                    },
                )
    except BaseException:
        traceback.print_exc(file=sys.stderr)
        return 1
    finally:
        if worker is not None:
            try:
                worker.close()
            except Exception:
                pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
