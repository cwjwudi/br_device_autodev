"""Thin CLI application for br-plc-toolchain with lazy local daemon reuse."""

from __future__ import annotations

import argparse
import json
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any

from br_plc_toolchain import __version__
from br_plc_toolchain.backends.pvi import parse_variable_ref
from br_plc_toolchain.config.loader import REPO_ROOT
from br_plc_toolchain.daemon import DaemonClient, DaemonError, dispatch_tool
from br_plc_toolchain.daemon.client import _process_alive
from br_plc_toolchain.daemon.dispatcher import load_mcp_server_modules
from .exit_codes import (
    EXIT_DAEMON,
    EXIT_ERROR,
    EXIT_OK,
    EXIT_POLICY,
    EXIT_VALIDATION,
    exit_code_for_payload,
)
from .skill_installer import install_skill


class _CliUsageError(Exception):
    def __init__(self, message: str, *, remediation: list[str] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.remediation = list(remediation) if remediation else []


class _FriendlyArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise _CliUsageError(message)


def _resolve_cwd_path(raw: str | None) -> str | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return text
    candidate = Path(text)
    if candidate.is_absolute():
        return str(candidate)
    cwd_candidate = Path.cwd() / candidate
    if cwd_candidate.exists():
        return str(cwd_candidate.resolve())
    return text


def _parse_json_value(raw: str, *, strict_json: bool = False) -> Any:
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        if strict_json:
            raise _CliUsageError(f"Invalid JSON value {raw!r}: {exc}") from exc
        return raw


def _parse_write_batch(ns: argparse.Namespace) -> list[dict[str, Any]]:
    writes_json = getattr(ns, "writes_json", None)
    writes_file = getattr(ns, "writes_file", None)
    set_items = getattr(ns, "set_items", None) or []

    provided = sum(bool(x) for x in (writes_json, writes_file, set_items))
    if provided == 0:
        raise _CliUsageError("Provide --writes-json, --writes-file, or one or more --set VAR=JSON_VALUE flags.")
    if provided > 1:
        raise _CliUsageError("Specify only one of --writes-json, --writes-file, or --set.")

    if writes_json:
        try:
            parsed = json.loads(writes_json)
        except json.JSONDecodeError as exc:
            raise _CliUsageError(f"Invalid --writes-json payload: {exc}") from exc
        if not isinstance(parsed, list):
            raise _CliUsageError("--writes-json must be a JSON array of {variable, value} objects.")
        return parsed

    if writes_file:
        path = Path(writes_file)
        try:
            parsed = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            raise _CliUsageError(f"Failed to read --writes-file {writes_file!r}: {exc}") from exc
        if not isinstance(parsed, list):
            raise _CliUsageError("--writes-file must contain a JSON array of {variable, value} objects.")
        return parsed

    result: list[dict[str, Any]] = []
    for item in set_items:
        if "=" not in item:
            raise _CliUsageError(f"Invalid --set entry {item!r}; expected VAR=JSON_VALUE.")
        var_name, raw_val = item.split("=", 1)
        var_name = var_name.strip()
        if not var_name:
            raise _CliUsageError(f"Invalid --set entry {item!r}; variable name is empty.")
        result.append({"variable": var_name, "value": _parse_json_value(raw_val)})
    return result


def _collect_common_args(ns: argparse.Namespace) -> dict[str, Any]:
    args: dict[str, Any] = {}
    if getattr(ns, "project_path", None) is not None:
        args["project_path"] = _resolve_cwd_path(ns.project_path)
    if getattr(ns, "target", None) is not None:
        args["target"] = ns.target
    if getattr(ns, "config", None) is not None:
        args["config"] = ns.config
    if getattr(ns, "targets_path", None) is not None:
        args["targets_path"] = _resolve_cwd_path(ns.targets_path)
    if getattr(ns, "toolchain", None) is not None:
        args["toolchain"] = ns.toolchain
    if getattr(ns, "toolchains_path", None) is not None:
        args["toolchains_path"] = _resolve_cwd_path(ns.toolchains_path)
    if getattr(ns, "timeout_seconds", None) is not None:
        args["timeout_seconds"] = ns.timeout_seconds
    return args


def _collect_runtime_args(ns: argparse.Namespace) -> dict[str, Any]:
    args: dict[str, Any] = {}
    if getattr(ns, "project_path", None) is not None:
        args["project_path"] = _resolve_cwd_path(ns.project_path)
    if getattr(ns, "target", None) is not None:
        args["target"] = ns.target
    if getattr(ns, "ip", None) is not None:
        args["ip"] = ns.ip
    if getattr(ns, "declared_role", None) is not None:
        args["declared_role"] = ns.declared_role
    if getattr(ns, "toolchain", None) is not None:
        args["toolchain"] = ns.toolchain
    if getattr(ns, "toolchains_path", None) is not None:
        args["toolchains_path"] = _resolve_cwd_path(ns.toolchains_path)
    return args


def _apply_variable_ref_args(args: dict[str, Any], ns: argparse.Namespace) -> None:
    raw_name = ns.name
    explicit_scope = getattr(ns, "scope", None)
    explicit_task = getattr(ns, "task", None)

    if explicit_scope == "global" and explicit_task is not None:
        raise _CliUsageError(
            "--task cannot be combined with --scope global.",
            remediation=[
                "For a global variable, omit --task (e.g. --name gVar or --scope global --name gVar).",
                "For a task variable, use --scope task --task <TaskName> --name <VarName> or --name <TaskName>:<VarName>.",
            ],
        )

    if explicit_scope is None and explicit_task is None:
        try:
            ref = parse_variable_ref(raw_name)
        except ValueError as exc:
            raise _CliUsageError(
                f"Invalid variable specification {raw_name!r}: {exc}",
                remediation=[
                    "For global variables: --name gVar (or --scope global --name gVar).",
                    "For task variables: --name Task:Var (or --scope task --task Task --name Var).",
                ],
            ) from exc
        args["scope"] = ref.scope
        args["name"] = ref.name
        if ref.task:
            args["task"] = ref.task
        return

    if explicit_scope == "task" and explicit_task is None:
        if ":" in raw_name:
            try:
                ref = parse_variable_ref(raw_name)
            except ValueError as exc:
                raise _CliUsageError(f"Invalid task variable specification {raw_name!r}: {exc}") from exc
            args["scope"] = "task"
            args["task"] = ref.task
            args["name"] = ref.name
            return
        raise _CliUsageError(
            "Task-scoped variables require --task <TaskName> (or pass --name Task:Var).",
            remediation=[
                f"If {raw_name!r} is a global variable: omit --scope or pass --scope global --name {raw_name}",
                f"If {raw_name!r} is a task variable: pass --name <TaskName>:{raw_name} or --scope task --task <TaskName> --name {raw_name}",
            ],
        )

    args["name"] = raw_name
    if explicit_scope is not None:
        args["scope"] = explicit_scope
    elif explicit_task is not None:
        args["scope"] = "task"
    if explicit_task is not None:
        args["task"] = explicit_task


def _make_global_parent() -> argparse.ArgumentParser:
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Emit strictly valid JSON to stdout.",
    )
    parent.add_argument(
        "--no-daemon",
        dest="no_daemon",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Execute directly in-process without starting or contacting the local daemon.",
    )
    parent.add_argument(
        "--daemon-dir",
        dest="daemon_dir",
        default=argparse.SUPPRESS,
        help="Override local daemon state directory.",
    )
    parent.add_argument(
        "--idle-timeout",
        dest="idle_timeout",
        type=float,
        default=argparse.SUPPRESS,
        help="Daemon idle auto-exit timeout in seconds (default: 900).",
    )
    return parent


def _make_common_parent() -> argparse.ArgumentParser:
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument("-p", "--project", dest="project_path", default=None, help="Project directory or .apj path.")
    parent.add_argument("-t", "--target", dest="target", default=None, help="Configured target name.")
    parent.add_argument("--config", dest="config", default=None, help="Automation Studio configuration name.")
    parent.add_argument("--targets-path", dest="targets_path", default=None, help="Explicit target config JSON path.")
    parent.add_argument("--toolchain", dest="toolchain", default=None, help="Global AS4/AS6 toolchain id.")
    parent.add_argument("--toolchains-path", dest="toolchains_path", default=None, help="Global toolchain registry path.")
    parent.add_argument("--timeout", dest="timeout_seconds", type=int, default=None, help="Command timeout in seconds.")
    return parent


def _make_runtime_parent() -> argparse.ArgumentParser:
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument("-p", "--project", dest="project_path", default=None, help="Project directory or .apj path.")
    parent.add_argument("-t", "--target", dest="target", default=None, help="Target name.")
    parent.add_argument("--ip", dest="ip", default=None, help="Target IP address (for runtime discovery).")
    parent.add_argument(
        "--declared-role",
        dest="declared_role",
        choices=["dedicated_test_plc", "production", "arsim"],
        default=None,
        help="Explicitly declared role for ephemeral runtime discovery.",
    )
    parent.add_argument("--toolchain", dest="toolchain", default=None, help="Global AS4/AS6 toolchain id.")
    parent.add_argument("--toolchains-path", dest="toolchains_path", default=None, help="Global toolchain registry path.")
    return parent


def _build_parser() -> _FriendlyArgumentParser:
    global_parent = _make_global_parent()
    common_parent = _make_common_parent()
    runtime_parent = _make_runtime_parent()

    parser = _FriendlyArgumentParser(
        prog="plc-cli",
        description="Public thin CLI for br-plc-toolchain (reuses schema validation, locks, policy, audit, and lazy local daemon).",
        parents=[global_parent],
    )
    parser.add_argument("--version", action="version", version=f"br-plc-toolchain {__version__}")

    sub = parser.add_subparsers(dest="command_group", required=True)

    # --- daemon ---
    p_daemon = sub.add_parser("daemon", help="Manage the lazy local PVI/session daemon.", parents=[global_parent])
    sub_daemon = p_daemon.add_subparsers(dest="daemon_action", required=True)
    sub_daemon.add_parser("status", help="Show local daemon status and active sessions.", parents=[global_parent]).set_defaults(handler="daemon_status")
    sub_daemon.add_parser("restart", help="Restart the local daemon.", parents=[global_parent]).set_defaults(handler="daemon_restart")
    sub_daemon.add_parser("stop", help="Gracefully stop the local daemon and release PVI.", parents=[global_parent]).set_defaults(handler="daemon_stop")

    # --- install-skill ---
    p_skill = sub.add_parser("install-skill", help="Install the project-level Skill into a downstream PLC project.", parents=[global_parent])
    p_skill.add_argument("--project-dir", required=True, help="Downstream PLC project root directory.")
    p_skill.add_argument(
        "--targets",
        nargs="+",
        default=None,
        help="Agent skill directories to install: all (default) or any of agents, gemini, codex, cursor.",
    )
    p_skill.add_argument("--force", action="store_true", default=False, help="Overwrite existing skill directories.")
    p_skill.add_argument("--dry-run", action="store_true", default=False, help="Preview without modifying files.")
    p_skill.set_defaults(handler="install_skill")

    # --- project & environment ---
    p_inspect = sub.add_parser("inspect", help="Inspect AS project topology and static integrity.", parents=[global_parent, common_parent])
    p_inspect.add_argument("--include-files", action="store_true", default=False, help="Include per-task source file lists.")
    p_inspect.add_argument("--no-check-integrity", action="store_true", default=False, help="Skip static XML/reference integrity checks.")
    p_inspect.set_defaults(handler="tool", tool_name="plc_inspect_project")

    p_init = sub.add_parser("init", help="Preview or create br-auto-dev.json for an AS project.", parents=[global_parent, common_parent])
    p_init.add_argument("--template", choices=["arsim", "test_plc_whitelist", "test_plc_blacklist"], default=None)
    p_init.add_argument("--ip", default=None, help="Optional target IP override.")
    p_init.add_argument("--overwrite", action="store_true", default=False, help="Allow overwriting existing br-auto-dev.json.")
    p_init.add_argument("--execute", action="store_true", default=False, help="Write br-auto-dev.json (omit to preview only).")
    p_init.set_defaults(handler="tool", tool_name="plc_init_project_config")

    sub.add_parser("validate", help="Validate project configuration, toolchain, and target.", parents=[global_parent, common_parent]).set_defaults(
        handler="tool", tool_name="plc_validate_environment"
    )
    sub.add_parser("doctor", help="Check local Python, AS, PVITransfer, PVI, and config health.", parents=[global_parent, common_parent]).set_defaults(
        handler="tool", tool_name="plc_doctor"
    )
    sub.add_parser("targets", help="List configured targets with IP, role, and download policy.", parents=[global_parent, common_parent]).set_defaults(
        handler="tool", tool_name="plc_list_targets"
    )

    # --- build & packages ---
    p_build = sub.add_parser("build", help="Build the Automation Studio project.", parents=[global_parent, common_parent])
    p_build.add_argument("--ruc", dest="build_ruc_package", action="store_true", default=False, help="Generate RUC package (-buildRUCPackage).")
    p_build.set_defaults(handler="tool", tool_name="plc_build_project")

    p_pkg = sub.add_parser("package", help="RUC package operations.", parents=[global_parent])
    sub_pkg = p_pkg.add_subparsers(dest="package_action", required=True)
    p_pkg_desc = sub_pkg.add_parser("describe", help="Describe RUC package metadata.", parents=[global_parent, common_parent])
    p_pkg_desc.add_argument("--package-path", default=None, help="Optional path to RUCPackage.zip.")
    p_pkg_desc.set_defaults(handler="tool", tool_name="plc_describe_ruc_package")

    # --- libraries ---
    p_lib = sub.add_parser("lib", help="Automation Studio library management.", parents=[global_parent])
    sub_lib = p_lib.add_subparsers(dest="lib_action", required=True)
    p_lib_find = sub_lib.add_parser("find", help="Find installed AS libraries declaring a symbol.", parents=[global_parent, common_parent])
    p_lib_find.add_argument("--symbol", required=True, help="Exact unresolved symbol name.")
    p_lib_find.set_defaults(handler="tool", tool_name="plc_find_library_for_symbol")

    p_lib_plan = sub_lib.add_parser("plan", help="Plan adding a library and dependencies without modifying files.", parents=[global_parent, common_parent])
    p_lib_plan.add_argument("--library", required=True, help="Exact AS library name.")
    p_lib_plan.add_argument("--version", default=None, help="Optional library/TP version.")
    p_lib_plan.set_defaults(handler="tool", tool_name="plc_plan_project_library")

    p_lib_add = sub_lib.add_parser("add", help="Transactionally add a library and validate with build.", parents=[global_parent, common_parent])
    p_lib_add.add_argument("--library", required=True, help="Exact AS library name.")
    p_lib_add.add_argument("--version", default=None, help="Optional library/TP version.")
    p_lib_add.add_argument("--no-rebuild", action="store_true", default=False, help="Skip validation rebuild after adding library.")
    p_lib_add.add_argument("--execute", action="store_true", default=False, help="Confirm writing project library files.")
    p_lib_add.set_defaults(handler="tool", tool_name="plc_add_project_library")

    # --- arsim ---
    p_arsim = sub.add_parser("arsim", help="ARsim occupancy, provisioning, and lifecycle management.", parents=[global_parent])
    sub_arsim = p_arsim.add_subparsers(dest="arsim_action", required=True)

    p_occ = sub_arsim.add_parser("occupancy", help="Check local ARsim loopback address occupancy.", parents=[global_parent, common_parent])
    p_occ.add_argument("--addresses", nargs="+", default=None, help="IPv4 loopback addresses to probe.")
    p_occ.set_defaults(handler="tool", tool_name="plc_check_arsim_occupancy")

    p_prov = sub_arsim.add_parser("provision", help="Provision and start an isolated ARsim instance.", parents=[global_parent, common_parent])
    p_prov.add_argument("--replace-existing", action="store_true", default=False, help="Replace an owned instance of the same project target.")
    p_prov.add_argument("--readiness", choices=["listening", "runtime", "run"], default=None, help="Required readiness level (run ensures CPU RUN mode).")
    p_prov.add_argument("--ensure-run", dest="ensure_run", action="store_true", default=False, help="Auto-warmstart once if ARsim boots into SERV mode.")
    p_prov.add_argument("--foreground", "--keepalive", dest="foreground", action="store_true", default=False, help="Keep CLI alive in foreground while ARsim runs (for job-scoped shells) and stop ARsim on SIGINT/SIGTERM.")
    p_prov.add_argument("--execute", action="store_true", default=False, help="Confirm ARsim provisioning.")
    p_prov.set_defaults(handler="tool", tool_name="plc_provision_arsim")

    p_alist = sub_arsim.add_parser("list", help="List registered codex-arsim instances.", parents=[global_parent, common_parent])
    p_alist.add_argument("--run-id", default=None, help="Filter by ARsim run_id.")
    p_alist.set_defaults(handler="tool", tool_name="plc_manage_arsim", manage_action="list")

    for act in ("stop", "restart", "clean"):
        p_act = sub_arsim.add_parser(act, help=f"{act.title()} owned codex-arsim instance(s).", parents=[global_parent, common_parent])
        p_act.add_argument("--run-id", default=None, help="Optional ARsim run_id.")
        if act == "clean":
            p_act.add_argument("--keep-latest", type=int, default=None, help="Number of newest stopped directories to keep.")
        p_act.add_argument("--execute", action="store_true", default=False, help=f"Confirm ARsim {act}.")
        p_act.set_defaults(handler="tool", tool_name="plc_manage_arsim", manage_action=act)

    p_astart = sub_arsim.add_parser("start", help="Start or reuse an ARsim simulation instance.", parents=[global_parent, common_parent])
    p_astart.add_argument("--start-wait", dest="start_wait_seconds", type=int, default=None, help="Seconds to wait after launching loader.")
    p_astart.add_argument("--readiness", choices=["process", "runtime", "run", "application"], default=None, help="Required readiness level (run ensures CPU RUN mode).")
    p_astart.add_argument("--ensure-run", dest="ensure_run", action="store_true", default=False, help="Auto-warmstart once if ARsim is in SERV mode.")
    p_astart.add_argument("--foreground", "--keepalive", dest="foreground", action="store_true", default=False, help="Keep CLI alive in foreground while ARsim runs (for job-scoped shells) and stop ARsim on SIGINT/SIGTERM.")
    p_astart.add_argument("--execute", action="store_true", default=False, help="Confirm starting ARsim.")
    p_astart.set_defaults(handler="tool", tool_name="plc_start_arsim")

    # --- probe & download ---
    sub.add_parser("probe", help="Read-only target probe via PVITransfer.", parents=[global_parent, common_parent]).set_defaults(
        handler="tool", tool_name="plc_probe_target"
    )

    p_dl = sub.add_parser("download", help="Download safety check, RUC transfer, and recovery status.", parents=[global_parent])
    sub_dl = p_dl.add_subparsers(dest="download_action", required=True)

    p_dl_chk = sub_dl.add_parser("check", help="Run download safety check without transferring.", parents=[global_parent, common_parent])
    p_dl_chk.add_argument("--package-path", default=None)
    p_dl_chk.add_argument("--transfer-pil-path", default=None)
    p_dl_chk.add_argument("--force-arsim-download", action="store_true", default=False)
    p_dl_chk.add_argument("--bypass-download-safety", action="store_true", default=False)
    p_dl_chk.set_defaults(handler="tool", tool_name="plc_check_download")

    p_dl_run = sub_dl.add_parser("run", help="Download RUC package after safety check passes.", parents=[global_parent, common_parent])
    p_dl_run.add_argument("--request-id", default=None, help="Caller-generated idempotency ID.")
    p_dl_run.add_argument("--package-path", default=None)
    p_dl_run.add_argument("--transfer-pil-path", default=None)
    p_dl_run.add_argument("--force-arsim-download", action="store_true", default=False)
    p_dl_run.add_argument("--bypass-download-safety", action="store_true", default=False)
    p_dl_run.add_argument("--async", dest="async_download", action="store_true", default=False, help="Submit download asynchronously via daemon and return request_id.")
    p_dl_run.add_argument("--execute", action="store_true", default=False, help="Confirm executing RUC download.")
    p_dl_run.set_defaults(handler="tool", tool_name="plc_download_ruc")

    p_dl_res = sub_dl.add_parser("result", help="Look up download status and evidence by request_id.", parents=[global_parent])
    p_dl_res.add_argument("--request-id", required=True, help="Download request_id.")
    p_dl_res.set_defaults(handler="tool", tool_name="plc_get_download_result")

    # --- offline variable catalog ---
    p_var = sub.add_parser("var", help="Offline project variable catalog search and listing.", parents=[global_parent])
    sub_var = p_var.add_subparsers(dest="var_action", required=True)
    p_var_list = sub_var.add_parser("list", help="Page through cached project variable catalog.", parents=[global_parent, common_parent])
    p_var_list.add_argument("--offset", type=int, default=None)
    p_var_list.add_argument("--limit", type=int, default=None)
    p_var_list.set_defaults(handler="tool", tool_name="plc_list_variables")

    p_var_search = sub_var.add_parser("search", help="Search cached project variable catalog.", parents=[global_parent, common_parent])
    p_var_search.add_argument("--query", default=None)
    p_var_search.add_argument("--module", default=None)
    p_var_search.add_argument("--access", choices=["read", "write"], default=None)
    p_var_search.add_argument("--offset", type=int, default=None)
    p_var_search.add_argument("--limit", type=int, default=None)
    p_var_search.set_defaults(handler="tool", tool_name="plc_search_variables")

    # --- runtime PVI ---
    p_rt = sub.add_parser("runtime", help="Online Runtime PVI inspection, read, write, and control.", parents=[global_parent])
    sub_rt = p_rt.add_subparsers(dest="runtime_action", required=True)

    sub_rt.add_parser("discover", help="Discover runtime target health and task list.", parents=[global_parent, runtime_parent]).set_defaults(
        handler="tool", tool_name="plc_discover_runtime_target"
    )
    sub_rt.add_parser("health", help="Check persistent PVI Manager, CPU, and cache health.", parents=[global_parent, runtime_parent]).set_defaults(
        handler="tool", tool_name="plc_runtime_health"
    )
    sub_rt.add_parser("tasks", help="List online PLC tasks.", parents=[global_parent, runtime_parent]).set_defaults(
        handler="tool", tool_name="plc_list_runtime_tasks"
    )

    p_rt_vars = sub_rt.add_parser("vars", help="List online task or global variable names.", parents=[global_parent, runtime_parent])
    p_rt_vars.add_argument("--scope", choices=["task", "global"], default=None)
    p_rt_vars.add_argument("--task", default=None)
    p_rt_vars.add_argument("--pattern", default=None)
    p_rt_vars.add_argument("--limit", type=int, default=None)
    p_rt_vars.add_argument("--offset", type=int, default=None)
    p_rt_vars.add_argument("--refresh", action="store_true", default=False)
    p_rt_vars.set_defaults(handler="tool", tool_name="plc_list_runtime_variables")

    p_rt_info = sub_rt.add_parser("info", help="Read online variable type, access rights, and optional expansion.", parents=[global_parent, runtime_parent])
    p_rt_info.add_argument("--scope", choices=["task", "global"], default=None)
    p_rt_info.add_argument("--task", default=None)
    p_rt_info.add_argument("--name", required=True, help="Variable name (supports Task:Var shorthand).")
    p_rt_info.add_argument("--expand", action="store_true", default=False)
    p_rt_info.add_argument("--max-depth", type=int, default=None)
    p_rt_info.add_argument("--max-fields", type=int, default=None)
    p_rt_info.set_defaults(handler="tool", tool_name="plc_get_runtime_variable_info")

    p_rt_read = sub_rt.add_parser("read", help="Read a single online PLC variable.", parents=[global_parent, runtime_parent])
    p_rt_read.add_argument("--scope", choices=["task", "global"], default=None)
    p_rt_read.add_argument("--task", default=None)
    p_rt_read.add_argument("--name", required=True, help="Variable name (supports Task:Var shorthand).")
    p_rt_read.set_defaults(handler="tool", tool_name="plc_read_runtime_variable")

    p_rt_rb = sub_rt.add_parser("read-batch", help="Read up to 128 online PLC variables in one batch.", parents=[global_parent, common_parent])
    p_rt_rb.add_argument("variables", nargs="+", help="Variable specs (e.g. Main:eState gAlive).")
    p_rt_rb.add_argument("--backend", choices=["runtime", "legacy"], default=None)
    p_rt_rb.add_argument("--ip", default=None)
    p_rt_rb.add_argument("--declared-role", choices=["dedicated_test_plc", "production", "arsim"], default=None)
    p_rt_rb.set_defaults(handler="tool", tool_name="plc_read_pvi_batch")

    p_rt_write = sub_rt.add_parser("write", help="Policy-gated write of a single online variable.", parents=[global_parent, runtime_parent])
    p_rt_write.add_argument("--scope", choices=["task", "global"], default=None)
    p_rt_write.add_argument("--task", default=None)
    p_rt_write.add_argument("--name", required=True, help="Variable name (supports Task:Var shorthand).")
    val_group = p_rt_write.add_mutually_exclusive_group(required=True)
    val_group.add_argument("--value", default=None, help="Value (JSON literals parsed: true/false/123/3.14; fallback string).")
    val_group.add_argument("--value-json", default=None, help="Strict JSON value.")
    p_rt_write.add_argument("--session-id", default=None)
    p_rt_write.add_argument("--execute", action="store_true", default=False, help="Confirm executing variable write.")
    p_rt_write.set_defaults(handler="tool", tool_name="plc_write_runtime_variable")

    p_rt_wb = sub_rt.add_parser("write-batch", help="Policy-gated atomic-preflight write of up to 20 variables.", parents=[global_parent, runtime_parent])
    p_rt_wb.add_argument("--writes-json", default=None, help="JSON array of {variable, value} objects.")
    p_rt_wb.add_argument("--writes-file", default=None, help="Path to JSON file containing [{variable, value}, ...].")
    p_rt_wb.add_argument("--set", dest="set_items", action="append", default=[], help="Repeatable VAR=JSON_VALUE entry.")
    p_rt_wb.add_argument("--readback-wait-ms", type=int, default=None)
    p_rt_wb.add_argument("--session-id", default=None)
    p_rt_wb.add_argument("--execute", action="store_true", default=False, help="Confirm executing batch write.")
    p_rt_wb.set_defaults(handler="tool", tool_name="plc_write_pvi_batch")

    p_rt_ctrl = sub_rt.add_parser("control", help="Trigger policy-checked Warmstart or Coldstart.", parents=[global_parent, runtime_parent])
    p_rt_ctrl.add_argument("--action", choices=["warmstart", "coldstart"], required=True)
    p_rt_ctrl.add_argument("--timeout", dest="timeout_seconds", type=int, default=None)
    p_rt_ctrl.add_argument("--execute", action="store_true", default=False, help="Confirm executing runtime restart.")
    p_rt_ctrl.set_defaults(handler="tool", tool_name="plc_control_runtime")

    # --- trace ---
    p_tr = sub.add_parser("trace", help="Asynchronous Runtime PVI tracing (persisted in local daemon).", parents=[global_parent])
    sub_tr = p_tr.add_subparsers(dest="trace_action", required=True)

    p_tr_start = sub_tr.add_parser("start", help="Start an asynchronous read-only PVI trace.", parents=[global_parent, runtime_parent])
    p_tr_start.add_argument("variables", nargs="+", help="Up to 128 variable specs.")
    p_tr_start.add_argument("--duration", dest="duration_seconds", type=int, default=None, help="Duration in seconds (1..600).")
    p_tr_start.add_argument("--interval-ms", type=int, default=None, help="Sampling interval in ms (>=5).")
    p_tr_start.add_argument(
        "--sampling-mode",
        choices=("auto", "cyclic_push", "async_batch", "polling_fast"),
        default=None,
        help="Sampling mode (default: auto).",
    )
    p_tr_start.set_defaults(handler="tool", tool_name="plc_start_pvi_trace")

    p_tr_status = sub_tr.add_parser("status", help="Get compact status of a trace.", parents=[global_parent, runtime_parent])
    p_tr_status.add_argument("--trace-id", required=True)
    p_tr_status.set_defaults(handler="tool", tool_name="plc_get_pvi_trace_status")

    p_tr_read = sub_tr.add_parser("read", help="Read columnar samples from a trace.", parents=[global_parent, runtime_parent])
    p_tr_read.add_argument("--trace-id", required=True)
    p_tr_read.add_argument("--from-ms", type=int, default=None)
    p_tr_read.add_argument("--to-ms", type=int, default=None)
    p_tr_read.add_argument("--max-samples", type=int, default=None)
    p_tr_read.add_argument("--downsample", type=int, default=None)
    p_tr_read.set_defaults(handler="tool", tool_name="plc_read_pvi_trace")

    p_tr_stop = sub_tr.add_parser("stop", help="Stop an active trace and return its summary.", parents=[global_parent, runtime_parent])
    p_tr_stop.add_argument("--trace-id", required=True)
    p_tr_stop.set_defaults(handler="tool", tool_name="plc_stop_pvi_trace")

    # --- cotrace (official B&R CoTrace library CLI controller) ---
    p_ct = sub.add_parser("cotrace", help="Control official B&R CoTrace via PLC CoTraceAgent and parse exported CSV.", parents=[global_parent])
    sub_ct = p_ct.add_subparsers(dest="cotrace_action", required=True)

    p_ct_status = sub_ct.add_parser("status", help="Read gCoTraceAgent.Status from target (read-only).", parents=[global_parent, runtime_parent])
    p_ct_status.add_argument("--agent-var", default="gCoTraceAgent", help="Root PLC agent struct variable name.")
    p_ct_status.set_defaults(handler="cotrace_status")

    p_ct_run = sub_ct.add_parser("run", help="Configure, trigger, wait for official CoTrace recording, and optionally fetch CSV.", parents=[global_parent, runtime_parent])
    p_ct_run.add_argument("data_points", nargs="+", help="1..16 CoTrace datapoint names (e.g. gVar, Task:var, *ACP:IF3.ST2_Axis1:355).")
    p_ct_run.add_argument("--agent-var", default="gCoTraceAgent", help="Root PLC agent struct variable name.")
    p_ct_run.add_argument("--duration", dest="duration_seconds", type=float, default=1.0, help="TotalRecordingTime in seconds.")
    p_ct_run.add_argument("--sample-time", dest="sample_time_seconds", type=float, default=0.0, help="PlcSampleTime in seconds (0=every task cycle).")
    p_ct_run.add_argument("--task-class", dest="pv_task_class", type=int, default=1, help="PV task class (1..8).")
    p_ct_run.add_argument("--trigger-offset", dest="trigger_offset_seconds", type=float, default=0.0, help="TriggerOffsetTime in seconds (negative=pre-trigger).")
    p_ct_run.add_argument("--trigger-dp", dest="trigger_data_point", default=None, help="Optional trigger datapoint name.")
    p_ct_run.add_argument("--trigger-condition", default=None, help="Trigger condition (in_window, goes_above_window, above_threshold, etc.).")
    p_ct_run.add_argument("--trigger-threshold", type=float, default=0.0, help="Trigger threshold.")
    p_ct_run.add_argument("--trigger-window", type=float, default=0.0, help="Trigger window.")
    p_ct_run.add_argument("--file-device", default="USER", help="PLC FileDevice for CoTraceDataSaveCsv.")
    p_ct_run.add_argument("--file-name", default="", help="Base CSV filename on PLC.")
    p_ct_run.add_argument("--local-user-dir", default=None, help="Local ARsim USER directory to copy CSV from.")
    p_ct_run.add_argument("--ftp-host", default=None, help="Optional PLC FTP host to pull CSV from.")
    p_ct_run.add_argument("--ftp-port", type=int, default=21, help="FTP port (default 21).")
    p_ct_run.add_argument("--ftp-user", default="anonymous", help="FTP username.")
    p_ct_run.add_argument("--ftp-password", default="", help="FTP password.")
    p_ct_run.add_argument("--ftp-dir", default="", help="Remote FTP directory.")
    p_ct_run.add_argument("--dest-dir", default=None, help="Local destination directory for fetched CSV/JSONL.")
    p_ct_run.add_argument("--timeout", dest="timeout_seconds", type=float, default=None, help="Overall wait timeout in seconds.")
    p_ct_run.add_argument("--execute", action="store_true", help="Confirm writing gCoTraceAgent configuration & starting recording.")
    p_ct_run.set_defaults(handler="cotrace_run")

    p_ct_parse = sub_ct.add_parser("parse", help="Parse an official CoTraceDataSaveCsv CSV file into stats and optional JSONL.", parents=[global_parent])
    p_ct_parse.add_argument("csv_path", help="Path to CoTrace CSV file.")
    p_ct_parse.add_argument("--jsonl-out", default=None, help="Optional JSONL output path.")
    p_ct_parse.add_argument("--separator", default=None, help="Optional CSV column separator override.")
    p_ct_parse.add_argument("--decimal-mark", default=".", help="Decimal mark ('.' or ',').")
    p_ct_parse.set_defaults(handler="cotrace_parse")

    # --- logger ---
    p_log = sub.add_parser("logger", help="PLC/AR Logger inspection (Safety modules blocked).", parents=[global_parent])
    sub_log = p_log.add_subparsers(dest="logger_action", required=True)
    p_log_read = sub_log.add_parser("read", help="Read a single logger module or aggregate multiple modules.", parents=[global_parent, common_parent])
    p_log_read.add_argument("--ip", default=None)
    p_log_read.add_argument("--logger-type", default=None)
    p_log_read.add_argument("--logger-name", default=None)
    p_log_read.add_argument("--format", dest="log_format", choices=[".csvx", ".html", ".arl", ".logpkg"], default=None)
    p_log_read.add_argument("--output-path", default=None)
    p_log_read.add_argument("--severity", default=None)
    p_log_read.add_argument("--limit", type=int, default=None)
    p_log_read.add_argument("--order", choices=["newest", "oldest"], default=None)
    p_log_read.add_argument("--keep-temp-files", action="store_true", default=False)
    p_log_read.add_argument("--mode", choices=["single", "aggregate"], default=None)
    p_log_read.add_argument("--modules", nargs="+", default=None)
    p_log_read.add_argument("--min-severity", choices=["info", "warning", "error"], default=None)
    p_log_read.add_argument("--since-minutes", type=float, default=None)
    p_log_read.add_argument("--max-entries", type=int, default=None)
    p_log_read.set_defaults(handler="tool", tool_name="plc_read_logger")

    # --- reports ---
    p_rep = sub.add_parser("report", help="Historical JSON reports under var/reports.", parents=[global_parent])
    sub_rep = p_rep.add_subparsers(dest="report_action", required=True)
    p_rep_list = sub_rep.add_parser("list", help="List recent report metadata.", parents=[global_parent, common_parent])
    p_rep_list.add_argument("--limit", type=int, default=None)
    p_rep_list.add_argument("--kind", choices=["all", "io_test", "verification", "closed_loop", "reset", "build", "other"], default=None)
    p_rep_list.add_argument("--status", choices=["all", "passed", "failed"], default=None)
    p_rep_list.set_defaults(handler="tool", tool_name="plc_list_reports")

    p_rep_show = sub_rep.add_parser("show", help="Read compact summary of one report.", parents=[global_parent, common_parent])
    p_rep_show.add_argument("--path", dest="report_path", required=True, help="Report filename or path.")
    p_rep_show.set_defaults(handler="tool", tool_name="plc_read_report_summary")

    # --- audit & logs ---
    p_audit = sub.add_parser("audit", help="Inspect toolchain audit events by attempt_id.", parents=[global_parent])
    sub_audit = p_audit.add_subparsers(dest="audit_action", required=True)
    p_audit_show = sub_audit.add_parser("show", help="Show audit events matching an attempt_id or event_id.", parents=[global_parent])
    p_audit_show.add_argument("attempt_id", nargs="?", default=None, help="Attempt/operation ID (or prefix) to look up.")
    p_audit_show.add_argument("--attempt-id", dest="attempt_id_flag", default=None, help="Attempt/operation ID (flag form).")
    p_audit_show.set_defaults(handler="audit_show")

    p_audit_list = sub_audit.add_parser("list", help="List recent audit events.", parents=[global_parent])
    p_audit_list.add_argument("--limit", type=int, default=20, help="Maximum number of recent audit events (default: 20).")
    p_audit_list.set_defaults(handler="audit_list")

    p_logs = sub.add_parser("logs", help="Inspect toolchain daemon, error, and build logs.", parents=[global_parent])
    sub_logs = p_logs.add_subparsers(dest="logs_action", required=True)
    p_logs_tail = sub_logs.add_parser("tail", help="Tail recent lines from daemon, error, or build logs.", parents=[global_parent])
    p_logs_tail.add_argument("--kind", choices=["all", "daemon", "error", "build"], default="all", help="Log category to tail (default: all).")
    p_logs_tail.add_argument("--lines", type=int, default=50, help="Number of trailing lines to return (default: 50).")
    p_logs_tail.add_argument("--file", dest="log_file", default=None, help="Optional specific log file path under var/.")
    p_logs_tail.set_defaults(handler="logs_tail")

    # --- generic guarded call ---
    p_call = sub.add_parser("call", help="Invoke an enabled tool by name with JSON arguments (full guardrails enforced).", parents=[global_parent])
    p_call.add_argument("tool_name", help="Enabled tool name (e.g. plc_doctor).")
    p_call.add_argument("--args-json", default=None, help="JSON object of tool arguments.")
    p_call.add_argument("--args-file", default=None, help="Path to JSON file containing tool arguments.")
    p_call.set_defaults(handler="generic_call")

    return parser


def _build_tool_arguments(tool_name: str, ns: argparse.Namespace) -> dict[str, Any]:
    if tool_name == "plc_get_download_result":
        return {"request_id": ns.request_id}

    if tool_name in {
        "plc_discover_runtime_target",
        "plc_runtime_health",
        "plc_list_runtime_tasks",
        "plc_list_runtime_variables",
        "plc_get_runtime_variable_info",
        "plc_read_runtime_variable",
        "plc_write_runtime_variable",
        "plc_write_pvi_batch",
        "plc_control_runtime",
        "plc_start_pvi_trace",
        "plc_get_pvi_trace_status",
        "plc_read_pvi_trace",
        "plc_stop_pvi_trace",
    }:
        args = _collect_runtime_args(ns)
        if tool_name == "plc_list_runtime_variables":
            for k in ("scope", "task", "pattern", "limit", "offset"):
                v = getattr(ns, k, None)
                if v is not None:
                    args[k] = v
            if ns.refresh:
                args["refresh"] = True
        elif tool_name == "plc_get_runtime_variable_info":
            _apply_variable_ref_args(args, ns)
            if ns.expand:
                args["expand"] = True
            if ns.max_depth is not None:
                args["max_depth"] = ns.max_depth
            if ns.max_fields is not None:
                args["max_fields"] = ns.max_fields
        elif tool_name == "plc_read_runtime_variable":
            _apply_variable_ref_args(args, ns)
        elif tool_name == "plc_write_runtime_variable":
            _apply_variable_ref_args(args, ns)
            if ns.value_json is not None:
                args["value"] = _parse_json_value(ns.value_json, strict_json=True)
            else:
                args["value"] = _parse_json_value(ns.value, strict_json=False)
            if ns.session_id is not None:
                args["session_id"] = ns.session_id
            args["execute"] = bool(ns.execute)
        elif tool_name == "plc_write_pvi_batch":
            args["writes"] = _parse_write_batch(ns)
            if ns.readback_wait_ms is not None:
                args["readback_wait_ms"] = ns.readback_wait_ms
            if ns.session_id is not None:
                args["session_id"] = ns.session_id
            args["execute"] = bool(ns.execute)
        elif tool_name == "plc_control_runtime":
            args["action"] = ns.action
            args["execute"] = bool(ns.execute)
            if ns.timeout_seconds is not None:
                args["timeout_seconds"] = ns.timeout_seconds
        elif tool_name == "plc_start_pvi_trace":
            args["variables"] = list(ns.variables)
            if ns.duration_seconds is not None:
                args["duration_seconds"] = ns.duration_seconds
            if ns.interval_ms is not None:
                args["interval_ms"] = ns.interval_ms
            if getattr(ns, "sampling_mode", None) is not None:
                args["sampling_mode"] = ns.sampling_mode
        elif tool_name in {"plc_get_pvi_trace_status", "plc_stop_pvi_trace"}:
            args["trace_id"] = ns.trace_id
        elif tool_name == "plc_read_pvi_trace":
            args["trace_id"] = ns.trace_id
            for k in ("from_ms", "to_ms", "max_samples", "downsample"):
                v = getattr(ns, k, None)
                if v is not None:
                    args[k] = v
        return args

    # Standard common-properties tools
    args = _collect_common_args(ns)
    if tool_name == "plc_inspect_project":
        if ns.include_files:
            args["include_files"] = True
        if ns.no_check_integrity:
            args["check_integrity"] = False
    elif tool_name == "plc_init_project_config":
        args["execute"] = bool(ns.execute)
        if ns.template is not None:
            args["template"] = ns.template
        if ns.ip is not None:
            args["ip"] = ns.ip
        if ns.overwrite:
            args["overwrite"] = True
    elif tool_name == "plc_build_project":
        if ns.build_ruc_package:
            args["build_ruc_package"] = True
    elif tool_name == "plc_describe_ruc_package":
        if ns.package_path is not None:
            args["package_path"] = _resolve_cwd_path(ns.package_path)
    elif tool_name == "plc_find_library_for_symbol":
        args["symbol"] = ns.symbol
    elif tool_name == "plc_plan_project_library":
        args["library"] = ns.library
        if ns.version is not None:
            args["version"] = ns.version
    elif tool_name == "plc_add_project_library":
        args["library"] = ns.library
        args["execute"] = bool(ns.execute)
        if ns.version is not None:
            args["version"] = ns.version
        if ns.no_rebuild:
            args["rebuild"] = False
    elif tool_name == "plc_check_arsim_occupancy":
        if ns.addresses:
            args["addresses"] = list(ns.addresses)
    elif tool_name == "plc_provision_arsim":
        args["execute"] = bool(ns.execute)
        if ns.replace_existing:
            args["replace_existing"] = True
        if getattr(ns, "readiness", None) is not None:
            args["readiness"] = ns.readiness
        if getattr(ns, "ensure_run", False):
            args["ensure_run"] = True
    elif tool_name == "plc_manage_arsim":
        args["action"] = ns.manage_action
        args["execute"] = False if ns.manage_action == "list" else bool(getattr(ns, "execute", False))
        if getattr(ns, "run_id", None) is not None:
            args["run_id"] = ns.run_id
        if getattr(ns, "keep_latest", None) is not None:
            args["keep_latest"] = ns.keep_latest
    elif tool_name == "plc_start_arsim":
        args["execute"] = bool(ns.execute)
        if ns.start_wait_seconds is not None:
            args["start_wait_seconds"] = ns.start_wait_seconds
        if ns.readiness is not None:
            args["readiness"] = ns.readiness
        if getattr(ns, "ensure_run", False):
            args["ensure_run"] = True
    elif tool_name == "plc_check_download":
        if ns.package_path is not None:
            args["package_path"] = _resolve_cwd_path(ns.package_path)
        if ns.transfer_pil_path is not None:
            args["transfer_pil_path"] = _resolve_cwd_path(ns.transfer_pil_path)
        if ns.force_arsim_download:
            args["force_arsim_download"] = True
        if ns.bypass_download_safety:
            args["bypass_download_safety"] = True
    elif tool_name == "plc_download_ruc":
        args["execute"] = bool(ns.execute)
        if ns.request_id is not None:
            args["request_id"] = ns.request_id
        if ns.package_path is not None:
            args["package_path"] = _resolve_cwd_path(ns.package_path)
        if ns.transfer_pil_path is not None:
            args["transfer_pil_path"] = _resolve_cwd_path(ns.transfer_pil_path)
        if ns.force_arsim_download:
            args["force_arsim_download"] = True
        if ns.bypass_download_safety:
            args["bypass_download_safety"] = True
    elif tool_name == "plc_list_variables":
        if ns.offset is not None:
            args["offset"] = ns.offset
        if ns.limit is not None:
            args["limit"] = ns.limit
    elif tool_name == "plc_search_variables":
        for k in ("query", "module", "access", "offset", "limit"):
            v = getattr(ns, k, None)
            if v is not None:
                args[k] = v
    elif tool_name == "plc_read_pvi_batch":
        args["variables"] = list(ns.variables)
        if ns.backend is not None:
            args["backend"] = ns.backend
        if ns.ip is not None:
            args["ip"] = ns.ip
        if ns.declared_role is not None:
            args["declared_role"] = ns.declared_role
    elif tool_name == "plc_read_logger":
        mapping = {
            "ip": "ip",
            "logger_type": "logger_type",
            "logger_name": "logger_name",
            "log_format": "format",
            "output_path": "output_path",
            "severity": "severity",
            "limit": "limit",
            "order": "order",
            "mode": "mode",
            "modules": "modules",
            "min_severity": "min_severity",
            "since_minutes": "since_minutes",
            "max_entries": "max_entries",
        }
        for attr, key in mapping.items():
            v = getattr(ns, attr, None)
            if v is not None:
                args[key] = v
        if ns.keep_temp_files:
            args["keep_temp_files"] = True
    elif tool_name == "plc_list_reports":
        for k in ("limit", "kind", "status"):
            v = getattr(ns, k, None)
            if v is not None:
                args[k] = v
    elif tool_name == "plc_read_report_summary":
        args["report_path"] = ns.report_path

    return args


def _format_human(payload: dict[str, Any]) -> str:
    status = "OK" if payload.get("ok") else "ERROR"
    tool = payload.get("tool") or payload.get("command") or "plc-cli"
    header = f"[{status}] {tool}"
    if payload.get("error"):
        code = payload.get("error_code") or "ERROR"
        header += f" ({code}): {payload['error']}"
    elif payload.get("summary"):
        header += f": {payload['summary']}"
    return header + "\n" + json.dumps(payload, ensure_ascii=False, indent=2)


def run_cli(argv: list[str] | None = None) -> tuple[int, dict[str, Any], bool]:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    wants_json = "--json" in raw_argv
    parser = _build_parser()

    try:
        ns = parser.parse_args(raw_argv)
    except _CliUsageError as exc:
        payload = {
            "ok": False,
            "error_code": "CLI_USAGE_ERROR",
            "stage": "validation",
            "error": exc.message,
            "exit_code": EXIT_VALIDATION,
        }
        return EXIT_VALIDATION, payload, wants_json
    except SystemExit as exc:
        code = int(exc.code) if isinstance(exc.code, int) else 0
        return code, {"ok": code == 0, "exit_code": code}, False

    json_output = bool(getattr(ns, "json_output", False))
    no_daemon = bool(getattr(ns, "no_daemon", False))
    daemon_dir_raw = getattr(ns, "daemon_dir", None)
    daemon_dir = Path(daemon_dir_raw).resolve() if daemon_dir_raw else None
    idle_timeout = getattr(ns, "idle_timeout", None)

    handler = getattr(ns, "handler", "")

    try:
        if handler in {"daemon_status", "daemon_restart", "daemon_stop"}:
            client = DaemonClient(state_dir=daemon_dir, idle_timeout_seconds=idle_timeout)
            if handler == "daemon_status":
                payload = client.status()
                payload.setdefault("command", "daemon status")
            elif handler == "daemon_restart":
                payload = client.restart()
                payload.setdefault("command", "daemon restart")
            else:
                payload = client.stop()
                payload.setdefault("command", "daemon stop")
            code = exit_code_for_payload(payload)
            payload["exit_code"] = code
            return code, payload, json_output

        if handler in {"audit_show", "audit_list", "logs_tail"}:
            load_mcp_server_modules()
            import audit as mcp_audit  # type: ignore[import-not-found]

            if handler == "audit_show":
                attempt_id = ns.attempt_id or ns.attempt_id_flag
                if not attempt_id:
                    raise _CliUsageError(
                        "audit show requires an attempt_id.",
                        remediation=["Example: plc-cli audit show <attempt_id> --json"],
                    )
                payload = mcp_audit.find_audit_events(attempt_id)
                payload.setdefault("command", "audit show")
            elif handler == "audit_list":
                payload = mcp_audit.list_audit_events(limit=int(ns.limit or 20))
                payload.setdefault("command", "audit list")
            else:
                payload = mcp_audit.tail_logs(
                    kind=str(ns.kind or "all"),
                    lines=int(ns.lines or 50),
                    file_name=ns.log_file,
                    repo_root=REPO_ROOT,
                )
                payload.setdefault("command", "logs tail")
            code = exit_code_for_payload(payload)
            payload["exit_code"] = code
            return code, payload, json_output

        if handler == "install_skill":
            payload = install_skill(
                ns.project_dir,
                targets=ns.targets,
                force=bool(ns.force),
                dry_run=bool(ns.dry_run),
            )
            code = exit_code_for_payload(payload)
            payload["exit_code"] = code
            return code, payload, json_output

        if handler == "cotrace_parse":
            from br_plc_toolchain.services.cotrace import parse_cotrace_csv

            payload = parse_cotrace_csv(
                ns.csv_path,
                jsonl_out=ns.jsonl_out,
                column_separator=ns.separator,
                decimal_mark=ns.decimal_mark,
            )
            payload["command"] = "cotrace parse"
            code = exit_code_for_payload(payload)
            payload["exit_code"] = code
            return code, payload, json_output

        if handler in {"cotrace_status", "cotrace_run"}:
            from br_plc_toolchain import CoTraceClient, CoTraceSpec, PviClient

            if handler == "cotrace_run" and not bool(ns.execute):
                payload = {
                    "ok": False,
                    "error_code": "CONFIRMATION_REQUIRED",
                    "error": "CONFIRMATION_REQUIRED: CoTrace run writes PLC agent configuration and requires --execute.",
                    "command": "cotrace run",
                    "exit_code": EXIT_POLICY,
                }
                return EXIT_POLICY, payload, json_output

            if getattr(ns, "project_path", None):
                pvi_ctx = PviClient.from_project(
                    _resolve_cwd_path(ns.project_path),
                    target=getattr(ns, "target", None),
                    toolchain=getattr(ns, "toolchain", None),
                    toolchains_path=getattr(ns, "toolchains_path", None),
                    isolate_process=True,
                )
            elif getattr(ns, "ip", None):
                pvi_ctx = PviClient.from_target(
                    ip=str(ns.ip),
                    name=getattr(ns, "target", None) or "cotrace_target",
                    declared_role=getattr(ns, "declared_role", None) or "arsim",
                    toolchain=getattr(ns, "toolchain", None),
                    toolchains_path=getattr(ns, "toolchains_path", None),
                    isolate_process=True,
                )
            else:
                raise _CliUsageError(
                    "cotrace status/run requires --project-path (-p) or --ip.",
                    remediation=["Example: plc-cli cotrace status -p <project_dir> -t arsim --json"],
                )
            try:
                with pvi_ctx as pvi_client:
                    ct = CoTraceClient(pvi_client, agent_var=str(ns.agent_var or "gCoTraceAgent"))
                    if handler == "cotrace_status":
                        payload = ct.status()
                        payload["command"] = "cotrace status"
                    else:
                        spec = CoTraceSpec(
                            data_points=list(ns.data_points),
                            duration_seconds=float(ns.duration_seconds),
                            sample_time_seconds=float(ns.sample_time_seconds),
                            pv_task_class=int(ns.pv_task_class),
                            trigger_offset_seconds=float(ns.trigger_offset_seconds),
                            trigger_data_point=ns.trigger_data_point,
                            trigger_condition=ns.trigger_condition,
                            trigger_threshold=float(ns.trigger_threshold),
                            trigger_window=float(ns.trigger_window),
                            file_device=str(ns.file_device),
                            file_name=str(ns.file_name or ""),
                            agent_var=str(ns.agent_var or "gCoTraceAgent"),
                        )
                        payload = ct.run(
                            spec,
                            execute=bool(ns.execute),
                            timeout_seconds=ns.timeout_seconds,
                            local_user_dir=ns.local_user_dir,
                            ftp_host=ns.ftp_host,
                            ftp_port=int(ns.ftp_port),
                            ftp_user=str(ns.ftp_user),
                            ftp_password=str(ns.ftp_password),
                            ftp_dir=str(ns.ftp_dir),
                            dest_dir=ns.dest_dir,
                        )
                        payload["command"] = "cotrace run"
            except PermissionError as exc:
                payload = {
                    "ok": False,
                    "error_code": "CONFIRMATION_REQUIRED",
                    "error": str(exc),
                    "command": "cotrace run",
                    "exit_code": EXIT_POLICY,
                }
                return EXIT_POLICY, payload, json_output
            code = exit_code_for_payload(payload)
            payload["exit_code"] = code
            return code, payload, json_output

        if handler == "generic_call":
            tool_name = ns.tool_name
            if ns.args_json and ns.args_file:
                raise _CliUsageError("Specify only one of --args-json or --args-file.")
            if ns.args_json:
                try:
                    arguments = json.loads(ns.args_json)
                except json.JSONDecodeError as exc:
                    raise _CliUsageError(f"Invalid --args-json: {exc}") from exc
            elif ns.args_file:
                try:
                    arguments = json.loads(Path(ns.args_file).read_text(encoding="utf-8-sig"))
                except (OSError, json.JSONDecodeError) as exc:
                    raise _CliUsageError(f"Failed to read --args-file: {exc}") from exc
            else:
                arguments = {}
            if not isinstance(arguments, dict):
                raise _CliUsageError("Tool arguments must be a JSON object.")
            async_download = False
        else:
            tool_name = ns.tool_name
            arguments = _build_tool_arguments(tool_name, ns)
            async_download = bool(getattr(ns, "async_download", False))

        if async_download and no_daemon:
            raise _CliUsageError("--async requires the local daemon and cannot be combined with --no-daemon.")

        if no_daemon:
            payload = dispatch_tool(
                tool_name,
                arguments,
                session_pool=None,
                cleanup_direct_runtime=True,
            )
            mode = "direct"
        else:
            client = DaemonClient(state_dir=daemon_dir, idle_timeout_seconds=idle_timeout)
            payload = client.invoke(tool_name, arguments, async_download=async_download)
            mode = "daemon"

        code = exit_code_for_payload(payload)
        payload["exit_code"] = code
        payload.setdefault("execution_mode", mode)
        if code == EXIT_OK and getattr(ns, "foreground", False) and tool_name in {"plc_start_arsim", "plc_provision_arsim"}:
            payload["foreground_keepalive"] = True
        return code, payload, json_output

    except _CliUsageError as exc:
        payload = {
            "ok": False,
            "error_code": "CLI_USAGE_ERROR",
            "stage": "validation",
            "error": exc.message,
            "exit_code": EXIT_VALIDATION,
        }
        if exc.remediation:
            payload["remediation"] = exc.remediation
        return EXIT_VALIDATION, payload, json_output
    except DaemonError as exc:
        payload = {
            "ok": False,
            "error_code": exc.error_code,
            "stage": "daemon",
            "error": str(exc),
            "exit_code": EXIT_DAEMON,
        }
        return EXIT_DAEMON, payload, json_output
    except (ValueError, FileNotFoundError) as exc:
        payload = {
            "ok": False,
            "error_code": "CONFIGURATION_ERROR",
            "stage": "configuration",
            "error": str(exc),
            "exit_code": EXIT_VALIDATION,
        }
        return EXIT_VALIDATION, payload, json_output
    except Exception as exc:
        payload = {
            "ok": False,
            "error_code": "INTERNAL_ERROR",
            "stage": "cli",
            "error": str(exc),
            "exit_code": EXIT_ERROR,
        }
        return EXIT_ERROR, payload, json_output


def _extract_arsim_pids(payload: dict[str, Any]) -> tuple[list[int], str | None]:
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    pids: list[int] = []
    for key in ("runtime_pid", "loader_pid", "process_id"):
        val = payload.get(key)
        if val is None and isinstance(data, dict):
            val = data.get(key)
        if isinstance(val, int) and val > 0 and val not in pids:
            pids.append(val)
    run_id = payload.get("run_id")
    if not run_id and isinstance(data, dict):
        run_id = data.get("run_id")
    return pids, (str(run_id) if run_id else None)


def _hold_arsim_foreground(payload: dict[str, Any]) -> int:
    watch_pids, run_id = _extract_arsim_pids(payload)
    stop_event = threading.Event()

    def _on_signal(_signum: int, _frame: Any) -> None:
        stop_event.set()

    for sig_name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _on_signal)
            except (OSError, ValueError):
                pass

    try:
        while not stop_event.wait(0.5):
            if watch_pids and not any(_process_alive(pid) for pid in watch_pids):
                return EXIT_OK
    except KeyboardInterrupt:
        stop_event.set()

    if stop_event.is_set():
        try:
            _, toolchain, *_ = load_mcp_server_modules()
            if run_id:
                import arsim_registry  # type: ignore[import-not-found]

                arsim_registry.stop_arsim_instance(
                    run_id=run_id,
                    execute=True,
                    occupancy=toolchain.plc_check_arsim_occupancy,
                    timeout_seconds=15,
                )
            else:
                for pid in watch_pids:
                    if _process_alive(pid):
                        toolchain.terminate_process_tree(pid)
        except Exception:
            pass
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

    code, payload, json_output = run_cli(argv)
    # argparse --help / --version already printed and exited cleanly
    if not payload or (set(payload.keys()) <= {"ok", "exit_code"} and code == EXIT_OK):
        return code

    foreground = bool(payload.get("foreground_keepalive")) and code == EXIT_OK
    if json_output:
        if foreground:
            sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
        else:
            sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        sys.stdout.flush()
    else:
        stream = sys.stdout if code == EXIT_OK else sys.stderr
        stream.write(_format_human(payload) + "\n")
        stream.flush()

    if foreground:
        return _hold_arsim_foreground(payload)
    return code
