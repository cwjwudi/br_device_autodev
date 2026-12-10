from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import time
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from schemas import TOOL_RISK_LEVELS


REPO_ROOT = Path(__file__).resolve().parents[2]
LOCK_DIR = REPO_ROOT / "var" / "locks"
DEFAULT_TARGETS_PATH = ""
DEFAULT_PROJECT_PATH = ""
DEFAULT_CONFIG = ""

TARGET_SCOPED_TOOLS = {
    name for name, risk in TOOL_RISK_LEVELS.items() if risk == "target_change"
}
PROJECT_SCOPED_TOOLS = {
    name for name, risk in TOOL_RISK_LEVELS.items() if risk == "project_write"
} | {"plc_build_project", "plc_run_arsim_closed_loop"}
CRITICAL_TOOLS = TARGET_SCOPED_TOOLS | PROJECT_SCOPED_TOOLS


BUILD_QUEUE_LOCK_KEY = "global:as_build"
DEFAULT_BUILD_QUEUE_TIMEOUT_SECONDS = 120.0


class LockConflict(RuntimeError):
    def __init__(self, key: str, path: Path, holder: dict[str, Any] | None = None):
        super().__init__(f"Resource is already locked: {key}")
        self.key = key
        self.path = path
        self.holder = holder or {}


class BuildQueueTimeout(LockConflict):
    def __init__(
        self,
        key: str,
        path: Path,
        holder: dict[str, Any] | None = None,
        *,
        waited_seconds: float = 0.0,
        timeout_seconds: float = DEFAULT_BUILD_QUEUE_TIMEOUT_SECONDS,
    ):
        RuntimeError.__init__(
            self,
            f"Timed out after {waited_seconds:.1f}s waiting for global Automation Studio build queue lock ({key}).",
        )
        self.key = key
        self.path = path
        self.holder = holder or {}
        self.waited_seconds = waited_seconds
        self.timeout_seconds = timeout_seconds


def load_build_queue_timeout_seconds(defaults_path: Path | None = None) -> float:
    path = defaults_path or (REPO_ROOT / "config" / "defaults" / "base.json")
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
        value = (payload.get("build") or {}).get("queue_timeout_seconds")
        if isinstance(value, (int, float)) and value >= 0:
            return float(value)
    except (OSError, json.JSONDecodeError, ValueError):
        pass
    return DEFAULT_BUILD_QUEUE_TIMEOUT_SECONDS


@dataclass
class FileLock:
    key: str
    path: Path
    token: str

    def release(self) -> None:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return
        if payload.get("token") != self.token:
            return
        for attempt in range(5):
            try:
                self.path.unlink(missing_ok=True)
                return
            except PermissionError:
                if attempt == 4:
                    return
                time.sleep(0.02)
            except OSError:
                # Deleting the lock file is best-effort: a stale lock is reclaimed
                # by acquire_lock() once it exceeds stale_after_seconds, so an
                # unlink failure (e.g. a sandboxed/recycle-bin-less environment)
                # must never turn a successful operation into an error.
                return


def _repo_path(value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else REPO_ROOT / path


def resolve_scope_context(arguments: dict[str, Any]) -> dict[str, Any]:
    import toolchain

    options = toolchain.resolve_call_options(arguments)
    context = {
        "environment": arguments.get("environment"),
        "target": options["target"],
        "project_path": options["project_path"],
        "config": options["config"],
        "targets_path": options["targets_path"],
        "target_role": None,
        "target_ip": None,
    }
    try:
        targets = json.loads(_repo_path(context["targets_path"]).read_text(encoding="utf-8-sig"))
        definitions = targets.get("targets") or {}
        target_config = definitions.get(context["target"])
        if target_config is None:
            target_config = next((value for name, value in definitions.items()
                                  if name.casefold() == context["target"].casefold()), None)
        if isinstance(target_config, dict):
            context["target_role"] = target_config.get("role")
            context["target_ip"] = target_config.get("ip")
    except (json.JSONDecodeError, OSError):
        pass
    if arguments.get("ip"):
        context["target_ip"] = str(arguments["ip"])
    else:
        runtime_service = getattr(toolchain, "current_runtime_service_if_any", lambda: toolchain._RUNTIME_SERVICE)()
        if not context["target_ip"] and runtime_service is not None:
            try:
                target, _ = runtime_service._resolve(context["target"])
                context["target_ip"], context["target_role"] = target.ip, target.role
            except (AttributeError, KeyError):
                pass
    if context["target_ip"]:
        try:
            address = ipaddress.ip_address(context["target_ip"])
            context["target_ip"] = str(getattr(address, "ipv4_mapped", None) or address)
        except ValueError:
            pass
    return context


def lock_keys_for_tool(tool: str, arguments: dict[str, Any]) -> list[str]:
    if tool == "plc_inspect_project":
        return []
    if tool == "plc_init_project_config":
        raw_proj = str(arguments.get("project_path") or "").strip()
        if not raw_proj:
            return []
        return [f"project_init:{_repo_path(raw_proj).resolve()}"]
    if tool == "plc_manage_arsim":
        action = str(arguments.get("action") or "list").strip().lower()
        if action == "list":
            return []
        keys = ["arsim:allocation"]
        try:
            context = resolve_scope_context(arguments)
            if context.get("target_ip"):
                keys.append(f"target:{context['target_ip']}")
        except (ValueError, OSError):
            pass
        return sorted(set(keys))
    context = resolve_scope_context(arguments)
    keys = []
    if tool == "plc_provision_arsim":
        keys.append("arsim:allocation")
    if tool == "plc_build_project" or (
        tool == "plc_add_project_library" and arguments.get("build_after_add", True) is not False
    ):
        keys.append(BUILD_QUEUE_LOCK_KEY)
    if tool in PROJECT_SCOPED_TOOLS:
        project = _repo_path(context["project_path"]).resolve()
        keys.append(f"project:{project}:{context['config']}")
    if tool in TARGET_SCOPED_TOOLS:
        targets = _repo_path(context["targets_path"]).resolve()
        identity = context.get("target_ip") or f"{targets}:{context['target']}"
        keys.append(f"target:{identity}")
    return sorted(set(keys))


def lock_path(key: str, directory: Path = LOCK_DIR) -> Path:
    label = re.sub(r"[^A-Za-z0-9_.-]+", "_", key).strip("_")[:48] or "resource"
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    return directory / f"{label}_{digest}.lock.json"


def _current_owner_identity() -> int | None:
    try:
        from download_job import owner_identity

        return owner_identity()
    except Exception:
        return None


def _holder_process_dead(holder: dict[str, Any]) -> bool:
    pid = holder.get("pid")
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        from download_job import owner_alive

        alive = owner_alive(pid, holder.get("owner_identity"))
        if alive is not None:
            return not alive
    except Exception:
        pass
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return False
        except ProcessLookupError:
            return True
        except PermissionError:
            return False
    return False


def acquire_lock(
    key: str,
    *,
    directory: Path = LOCK_DIR,
    metadata: dict[str, Any] | None = None,
    stale_after_seconds: int = 7200,
) -> FileLock:
    directory.mkdir(parents=True, exist_ok=True)
    path = lock_path(key, directory)
    token = uuid.uuid4().hex
    payload: dict[str, Any] = {
        "key": key,
        "token": token,
        "pid": os.getpid(),
        "created_epoch": time.time(),
        "metadata": metadata or {},
    }
    identity = _current_owner_identity()
    if identity is not None:
        payload["owner_identity"] = identity

    for attempt in range(2):
        try:
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                holder = json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                holder = {}
            try:
                file_time = path.stat().st_mtime
            except FileNotFoundError:
                continue
            age = time.time() - float(holder.get("created_epoch") or file_time)
            holder_meta = holder.get("metadata") or {}
            reclaim_reason: str | None = None
            if holder_meta.get("managed_download") is True and holder_meta.get("operation_id") and isinstance(holder.get("pid"), int):
                from download_job import owner_alive, remaining_processes

                stale = owner_alive(holder["pid"], holder.get("owner_identity")) is False and remaining_processes(holder_meta["operation_id"]) == 0
                if stale:
                    reclaim_reason = "dead_download_owner"
            else:
                if _holder_process_dead(holder):
                    stale = True
                    reclaim_reason = "dead_owner_pid"
                elif age > stale_after_seconds:
                    stale = True
                    reclaim_reason = "stale_age"
                else:
                    stale = False
            if attempt == 0 and stale:
                try:
                    with (directory / "lock_reclaim.log").open("a", encoding="utf-8") as stream:
                        stream.write(
                            json.dumps(
                                {
                                    "epoch": time.time(),
                                    "key": key,
                                    "reason": reclaim_reason,
                                    "previous_pid": holder.get("pid"),
                                    "previous_tool": holder_meta.get("tool"),
                                    "new_pid": os.getpid(),
                                },
                                ensure_ascii=False,
                            )
                            + "\n"
                        )
                except OSError:
                    pass
                path.unlink(missing_ok=True)
                continue
            raise LockConflict(key, path, holder)
        else:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
            return FileLock(key=key, path=path, token=token)

    raise LockConflict(key, path)


@contextmanager
def acquire_locks(
    keys: list[str],
    *,
    directory: Path = LOCK_DIR,
    metadata: dict[str, Any] | None = None,
    wait_timeout_seconds: float = 0.0,
    poll_interval_seconds: float = 0.5,
    is_cancelled: Callable[[], bool] | None = None,
) -> Iterator[list[FileLock]]:
    ordered_keys = sorted(set(keys))
    locks: list[FileLock] = []
    started = time.monotonic()
    deadline = started + max(0.0, float(wait_timeout_seconds))
    poll = max(0.01, float(poll_interval_seconds))
    try:
        while True:
            acquired: list[FileLock] = []
            try:
                for key in ordered_keys:
                    acquired.append(acquire_lock(key, directory=directory, metadata=metadata))
                locks = acquired
                break
            except LockConflict as exc:
                for item in reversed(acquired):
                    item.release()
                if is_cancelled is not None and is_cancelled():
                    raise RuntimeError(
                        f"OPERATION_CANCELLED: cancelled while waiting for lock {exc.key}"
                    ) from exc
                remaining = deadline - time.monotonic()
                if wait_timeout_seconds <= 0.0 or remaining <= 0.0:
                    waited = max(0.0, time.monotonic() - started)
                    if wait_timeout_seconds > 0.0 and exc.key == BUILD_QUEUE_LOCK_KEY:
                        raise BuildQueueTimeout(
                            exc.key,
                            exc.path,
                            exc.holder,
                            waited_seconds=waited,
                            timeout_seconds=float(wait_timeout_seconds),
                        ) from exc
                    raise
                time.sleep(min(poll, remaining))
        yield locks
    finally:
        for item in reversed(locks):
            item.release()
