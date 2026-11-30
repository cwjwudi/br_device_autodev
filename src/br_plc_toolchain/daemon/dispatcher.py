"""Shared safe tool dispatcher bridging CLI/Daemon to the MCP server guard pipeline."""

from __future__ import annotations

import hashlib
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from br_plc_toolchain import __version__
from br_plc_toolchain.config.loader import REPO_ROOT
from .session_pool import DaemonSessionPool


_MCP_SERVER_DIR = REPO_ROOT / "tools" / "mcp_server"

_RUNTIME_TOOLS = {
    "plc_discover_runtime_target",
    "plc_runtime_health",
    "plc_save_runtime_target",
    "plc_list_runtime_tasks",
    "plc_list_runtime_variables",
    "plc_get_runtime_variable_info",
    "plc_read_runtime_variable",
    "plc_read_pvi_batch",
    "plc_write_runtime_variable",
    "plc_write_pvi_batch",
    "plc_control_runtime",
    "plc_start_pvi_trace",
    "plc_get_pvi_trace_status",
    "plc_read_pvi_trace",
    "plc_stop_pvi_trace",
    "plc_open_test_session",
    "plc_close_test_session",
}


def ensure_mcp_server_importable() -> None:
    mcp_dir = str(_MCP_SERVER_DIR)
    if mcp_dir not in sys.path:
        sys.path.insert(0, mcp_dir)


def load_mcp_server_modules():
    ensure_mcp_server_importable()
    import download  # type: ignore[import-not-found]
    import download_recovery  # type: ignore[import-not-found]
    import locks  # type: ignore[import-not-found]
    import schemas  # type: ignore[import-not-found]
    import server  # type: ignore[import-not-found]
    import toolchain  # type: ignore[import-not-found]

    return server, toolchain, download, download_recovery, locks, schemas


def code_fingerprint(repo_root: Path = REPO_ROOT) -> str:
    """Compute a fast deterministic fingerprint of package + MCP server source files."""
    override = os.environ.get("BR_PLC_DAEMON_CODE_FINGERPRINT")
    if override:
        return override.strip()

    hasher = hashlib.sha256()
    hasher.update(__version__.encode("utf-8"))
    roots = [
        repo_root / "src" / "br_plc_toolchain",
        repo_root / "tools" / "mcp_server",
        repo_root / "config" / "mcp",
    ]
    files: list[Path] = []
    for root in roots:
        if not root.exists():
            continue
        for path in root.rglob("*"):
            if path.is_file() and path.suffix.lower() in {".py", ".json"}:
                files.append(path)
    for path in sorted(files):
        try:
            stat = path.stat()
            rel = path.relative_to(repo_root).as_posix()
            hasher.update(f"{rel}:{stat.st_size}:{stat.st_mtime_ns}\n".encode("utf-8"))
        except OSError:
            continue
    return hasher.hexdigest()[:16]


def dispatch_tool(
    tool_name: str,
    arguments: dict[str, Any],
    *,
    session_pool: DaemonSessionPool | None = None,
    operation_id: str | None = None,
    download_busy: bool = False,
    cleanup_direct_runtime: bool = False,
) -> dict[str, Any]:
    """Execute one toolchain tool through the full MCP validation, lock, policy, and audit pipeline."""
    server, toolchain, download, _download_recovery, _locks, _schemas = load_mcp_server_modules()
    op_id = operation_id or uuid.uuid4().hex
    received_at = time.monotonic()

    scoped_entry = None
    scoped_token = None
    if session_pool is not None and tool_name in _RUNTIME_TOOLS:
        scoped_entry = session_pool.resolve_for_tool(tool_name, arguments)
        scoped_token = toolchain.set_scoped_runtime(
            scoped_entry.service,
            scoped_entry.trace_manager,
        )

    time_token = download.RECEIVED_AT.set(received_at)
    try:
        response = server.handle_tools_call(
            {"name": tool_name, "arguments": arguments},
            operation_id=op_id,
            download_busy=download_busy,
        )
    finally:
        download.RECEIVED_AT.reset(time_token)
        if scoped_token is not None:
            toolchain.reset_scoped_runtime(scoped_token)
        if cleanup_direct_runtime and session_pool is None:
            toolchain.close_runtime_pvi_service()

    payload = response.get("structuredContent")
    if not isinstance(payload, dict):
        payload = {"ok": not bool(response.get("isError")), "tool": tool_name}
    else:
        payload = dict(payload)

    payload.setdefault("tool", tool_name)
    if "ok" not in payload:
        payload["ok"] = not bool(response.get("isError"))

    if (
        session_pool is not None
        and scoped_entry is not None
        and tool_name == "plc_start_pvi_trace"
        and payload.get("ok")
    ):
        trace_id = payload.get("trace_id") or (payload.get("data") or {}).get("trace_id")
        if isinstance(trace_id, str) and trace_id:
            session_pool.register_trace(trace_id, scoped_entry.scope_key)

    return payload
