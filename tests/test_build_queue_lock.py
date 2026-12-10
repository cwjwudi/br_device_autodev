"""Tests for cross-project global build queue lock (Phase 3.2)."""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
MCP_DIR = REPO_ROOT / "tools" / "mcp_server"
if str(MCP_DIR) not in sys.path:
    sys.path.insert(0, str(MCP_DIR))

import locks  # noqa: E402
import server  # noqa: E402


def test_lock_keys_include_global_as_build_for_build_tools(tmp_path: Path) -> None:
    proj_a = tmp_path / "proj_a" / "A.apj"
    proj_a.parent.mkdir(parents=True)
    proj_a.write_text("<Project />", encoding="utf-8")

    build_keys = locks.lock_keys_for_tool(
        "plc_build_project",
        {"project_path": str(proj_a), "config": "Config1", "target": "arsim"},
    )
    assert locks.BUILD_QUEUE_LOCK_KEY in build_keys

    lib_with_build = locks.lock_keys_for_tool(
        "plc_add_project_library",
        {"project_path": str(proj_a), "config": "Config1", "library": "brsystem", "build_after_add": True},
    )
    assert locks.BUILD_QUEUE_LOCK_KEY in lib_with_build

    lib_without_build = locks.lock_keys_for_tool(
        "plc_add_project_library",
        {"project_path": str(proj_a), "config": "Config1", "library": "brsystem", "build_after_add": False},
    )
    assert locks.BUILD_QUEUE_LOCK_KEY not in lib_without_build


def test_concurrent_cross_project_builds_queue_instead_of_conflicting(tmp_path: Path) -> None:
    events: list[tuple[str, float]] = []
    first_entered = threading.Event()

    def run_build_a() -> None:
        with locks.acquire_locks(
            [locks.BUILD_QUEUE_LOCK_KEY, "project:A:Config1"],
            directory=tmp_path,
            metadata={"tool": "plc_build_project", "project_path": "C:/projA/A.apj", "config": "Config1"},
            wait_timeout_seconds=5.0,
            poll_interval_seconds=0.05,
        ):
            events.append(("A_start", time.monotonic()))
            first_entered.set()
            time.sleep(0.35)
            events.append(("A_end", time.monotonic()))

    def run_build_b() -> None:
        assert first_entered.wait(timeout=2.0)
        with locks.acquire_locks(
            [locks.BUILD_QUEUE_LOCK_KEY, "project:B:Config1"],
            directory=tmp_path,
            metadata={"tool": "plc_build_project", "project_path": "C:/projB/B.apj", "config": "Config1"},
            wait_timeout_seconds=5.0,
            poll_interval_seconds=0.05,
        ):
            events.append(("B_start", time.monotonic()))
            time.sleep(0.1)
            events.append(("B_end", time.monotonic()))

    t_a = threading.Thread(target=run_build_a)
    t_b = threading.Thread(target=run_build_b)
    t_a.start()
    t_b.start()
    t_a.join(timeout=5.0)
    t_b.join(timeout=5.0)

    order = [name for name, _ in events]
    assert order == ["A_start", "A_end", "B_start", "B_end"]
    ts = dict(events)
    assert ts["B_start"] >= ts["A_end"]


def test_build_queue_timeout_returns_retryable_error_with_holder_details(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj_a = tmp_path / "proj_a" / "A.apj"
    proj_b = tmp_path / "proj_b" / "B.apj"
    proj_a.parent.mkdir(parents=True)
    proj_b.parent.mkdir(parents=True)
    proj_a.write_text("<Project />", encoding="utf-8")
    proj_b.write_text("<Project />", encoding="utf-8")

    monkeypatch.setattr(server, "LOCK_DIR", tmp_path / "locks")
    monkeypatch.setattr(server, "AUDIT_DIR", tmp_path / "audit")
    monkeypatch.setattr(server, "load_build_queue_timeout_seconds", lambda: 0.25)

    with locks.acquire_locks(
        [locks.BUILD_QUEUE_LOCK_KEY],
        directory=tmp_path / "locks",
        metadata={
            "tool": "plc_build_project",
            "project_path": str(proj_a),
            "config": "Config1",
        },
    ):
        response = server.handle_tools_call(
            {
                "name": "plc_build_project",
                "arguments": {
                    "project_path": str(proj_b),
                    "config": "Config1",
                    "target": "arsim",
                },
            }
        )

    assert response["isError"] is True
    payload = response["structuredContent"]
    assert payload["error_code"] == "BUILD_QUEUE_TIMEOUT"
    assert payload["retryable"] is True
    details = payload["details"]
    assert details["holder_project_path"] == str(proj_a)
    assert details["holder_config"] == "Config1"
    assert isinstance(details["holder_pid"], int)
    assert details["holder_elapsed_seconds"] is not None
    assert details["queue_timeout_seconds"] == pytest.approx(0.25)


def test_build_queue_respects_cancellation(tmp_path: Path) -> None:
    cancelled = threading.Event()
    timer = threading.Timer(0.15, cancelled.set)
    timer.start()
    try:
        with locks.acquire_locks([locks.BUILD_QUEUE_LOCK_KEY], directory=tmp_path):
            with pytest.raises(RuntimeError, match="OPERATION_CANCELLED"):
                locks.acquire_locks(
                    [locks.BUILD_QUEUE_LOCK_KEY],
                    directory=tmp_path,
                    wait_timeout_seconds=5.0,
                    poll_interval_seconds=0.05,
                    is_cancelled=cancelled.is_set,
                ).__enter__()
    finally:
        timer.cancel()
