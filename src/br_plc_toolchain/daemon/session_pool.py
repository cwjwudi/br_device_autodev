"""Per-(project_root, target) session pool for the lazy local daemon."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from br_plc_toolchain.config import load_project_config
from br_plc_toolchain.config.loader import REPO_ROOT
from br_plc_toolchain.services import RuntimePviService, TraceManager


ScopeKey = tuple[str, str]


def _norm_root(value: str) -> str:
    if not value or value == "__ephemeral__":
        return "__ephemeral__"
    return os.path.normcase(os.path.abspath(value))


@dataclass
class SessionEntry:
    scope_key: ScopeKey
    project_root: str
    target: str
    service: Any
    trace_manager: Any
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    last_used_monotonic: float = field(default_factory=time.monotonic)
    last_used_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def touch(self) -> None:
        self.last_used_monotonic = time.monotonic()
        self.last_used_at = datetime.now(UTC).isoformat()


class DaemonSessionPool:
    """Isolate RuntimePviService and TraceManager instances by (project_root, target)."""

    def __init__(
        self,
        *,
        repo_root: Path = REPO_ROOT,
        service_factory: Callable[[], Any] | None = None,
        trace_factory: Callable[[Any], Any] | None = None,
    ) -> None:
        self._repo_root = repo_root
        self._service_factory = service_factory or RuntimePviService
        self._trace_factory = trace_factory or (lambda svc: TraceManager(svc))
        self._lock = threading.RLock()
        self._sessions: dict[ScopeKey, SessionEntry] = {}
        self._trace_owners: dict[str, ScopeKey] = {}
        self._closed = False

    def resolve_scope_key(self, arguments: dict[str, Any]) -> tuple[ScopeKey, str, str]:
        raw_project = str(arguments.get("project_path") or "").strip()
        project_config: dict[str, Any] = {}
        config_path: Path | None = None
        if raw_project:
            try:
                project_config, config_path = load_project_config(raw_project, self._repo_root)
            except (ValueError, OSError):
                project_config, config_path = {}, None

        if config_path is not None:
            project_root_display = str(config_path.parent.resolve())
        elif raw_project:
            candidate = Path(raw_project)
            if not candidate.is_absolute():
                candidate = self._repo_root / candidate
            resolved = candidate.resolve()
            project_root_display = str(resolved.parent if resolved.is_file() else resolved)
        else:
            project_root_display = "__ephemeral__"

        target = str(
            arguments.get("target")
            or project_config.get("target")
            or arguments.get("ip")
            or "default"
        ).strip() or "default"

        scope_key: ScopeKey = (_norm_root(project_root_display), target.casefold())
        return scope_key, project_root_display, target

    def get_or_create(self, arguments: dict[str, Any]) -> SessionEntry:
        scope_key, project_root_display, target = self.resolve_scope_key(arguments)
        with self._lock:
            if self._closed:
                raise RuntimeError("DaemonSessionPool is closed")
            entry = self._sessions.get(scope_key)
            if entry is None:
                service = self._service_factory()
                trace_manager = self._trace_factory(service)
                entry = SessionEntry(
                    scope_key=scope_key,
                    project_root=project_root_display,
                    target=target,
                    service=service,
                    trace_manager=trace_manager,
                )
                self._sessions[scope_key] = entry
            entry.touch()
            return entry

    def register_trace(self, trace_id: str, scope_key: ScopeKey) -> None:
        if not trace_id:
            return
        with self._lock:
            self._trace_owners[trace_id] = scope_key

    def resolve_for_tool(self, tool_name: str, arguments: dict[str, Any]) -> SessionEntry:
        trace_id = str(arguments.get("trace_id") or "").strip()
        if trace_id and tool_name in {
            "plc_get_pvi_trace_status",
            "plc_read_pvi_trace",
            "plc_stop_pvi_trace",
        }:
            with self._lock:
                owner = self._trace_owners.get(trace_id)
                if owner is not None and owner in self._sessions:
                    entry = self._sessions[owner]
                    entry.touch()
                    return entry
                # Fallback: scan existing sessions for the trace_id in memory
                for entry in self._sessions.values():
                    traces = getattr(entry.trace_manager, "_traces", None)
                    if isinstance(traces, dict) and trace_id in traces:
                        self._trace_owners[trace_id] = entry.scope_key
                        entry.touch()
                        return entry
        return self.get_or_create(arguments)

    def active_trace_count(self) -> int:
        count = 0
        with self._lock:
            entries = list(self._sessions.values())
        for entry in entries:
            tm = entry.trace_manager
            tm_lock = getattr(tm, "_lock", None)
            traces = getattr(tm, "_traces", None)
            if not isinstance(traces, dict):
                continue
            if tm_lock is not None:
                with tm_lock:
                    trace_list = list(traces.values())
            else:
                trace_list = list(traces.values())
            for trace in trace_list:
                t_lock = getattr(trace, "lock", None)
                if t_lock is not None:
                    with t_lock:
                        if getattr(trace, "state", None) == "running":
                            count += 1
                elif getattr(trace, "state", None) == "running":
                    count += 1
        return count

    def summary(self) -> dict[str, Any]:
        with self._lock:
            entries = list(self._sessions.values())
            trace_count_known = len(self._trace_owners)
        sessions_info: list[dict[str, Any]] = []
        active_traces_total = 0
        for entry in entries:
            manager = getattr(entry.service, "manager", None)
            active_targets = []
            if manager is not None and callable(getattr(manager, "active_targets", None)):
                try:
                    active_targets = list(manager.active_targets())
                except Exception:
                    active_targets = []
            active_traces = 0
            traces = getattr(entry.trace_manager, "_traces", None)
            if isinstance(traces, dict):
                for trace in list(traces.values()):
                    if getattr(trace, "state", None) == "running":
                        active_traces += 1
            active_traces_total += active_traces
            sessions_info.append(
                {
                    "project_root": entry.project_root,
                    "target": entry.target,
                    "active_workers": active_targets,
                    "active_traces": active_traces,
                    "created_at": entry.created_at,
                    "last_used_at": entry.last_used_at,
                }
            )
        return {
            "session_count": len(sessions_info),
            "active_traces": active_traces_total,
            "tracked_trace_ids": trace_count_known,
            "sessions": sessions_info,
        }

    def close_all(self) -> None:
        with self._lock:
            self._closed = True
            entries = list(self._sessions.values())
            self._sessions.clear()
            self._trace_owners.clear()
        for entry in entries:
            try:
                entry.trace_manager.close()
            except Exception:
                pass
            try:
                entry.service.close()
            except Exception:
                pass
