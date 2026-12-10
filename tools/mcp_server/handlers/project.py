"""MCP tool handlers for project."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import toolchain as tc


def _resolve_toolchain_arguments(arguments: dict[str, Any]):
    from br_plc_toolchain.config import resolve_toolchain

    options = tc.resolve_call_options(arguments)
    registry_path = options["toolchains_path"]
    return resolve_toolchain(options["toolchain"] or None, registry_path=registry_path)


def plc_list_toolchains(arguments: dict[str, Any]) -> dict[str, Any]:
    from br_plc_toolchain.config import list_toolchains

    options = tc.resolve_call_options(arguments)
    data = list_toolchains(registry_path=options["toolchains_path"])
    return tc.wrap_result("plc_list_toolchains", "ListToolchains", data, "")


def plc_get_toolchain(arguments: dict[str, Any]) -> dict[str, Any]:
    resolved = _resolve_toolchain_arguments(arguments)
    data = {"ok": True, "toolchain": resolved.to_dict()}
    return tc.wrap_result("plc_get_toolchain", "GetToolchain", data, "")


def plc_get_target_config(arguments: dict[str, Any]) -> dict[str, Any]:
    options = tc.resolve_call_options(arguments, default_target="arsim")
    target = options["target"]
    data = tc.run_plc_toolchain(
        "GetTargetConfig",
        target=target,
        project_path=options["project_path"],
        config=options["config"],
        targets_path=options["targets_path"],
        toolchain=options["toolchain"],
        toolchains_path=options["toolchains_path"],
        timeout_seconds=int(arguments.get("timeout_seconds") or 30),
    )
    return tc.wrap_result("plc_get_target_config", "GetTargetConfig", data, target)


def plc_list_targets(arguments: dict[str, Any]) -> dict[str, Any]:
    options = tc.resolve_call_options(arguments, default_target="arsim")
    target = options["target"]
    data = tc.run_plc_toolchain(
        "ListTargets",
        target=target,
        project_path=options["project_path"],
        config=options["config"],
        targets_path=options["targets_path"],
        toolchain=options["toolchain"],
        toolchains_path=options["toolchains_path"],
        timeout_seconds=int(arguments.get("timeout_seconds") or 30),
    )
    return tc.wrap_result("plc_list_targets", "ListTargets", data, target)


def plc_list_environments(arguments: dict[str, Any]) -> dict[str, Any]:
    data = {"command": "ListEnvironments", "ok": False,
            "error": "Named environments are no longer supported; use project_path and target."}
    return tc.wrap_result("plc_list_environments", "ListEnvironments", data, "")


def run_symbol_index(arguments: dict[str, Any], *, search: bool) -> dict[str, Any]:
    options = tc.resolve_call_options(arguments, default_target="arsim")
    script = tc.REPO_ROOT / "tools" / "plc_symbol_index.py"
    project_file = Path(options["project_path"])
    if not project_file.is_absolute():
        project_file = tc.REPO_ROOT / project_file
    config_file = options["project_config_path"]
    catalog_dir = Path(config_file).parent if config_file else project_file.parent
    catalog_path = catalog_dir / ".br-auto-dev" / "plc_symbol_catalog.json"
    args = [
        "python",
        str(script),
        "--targets-file",
        options["targets_path"],
        "--project-root",
        str(project_file.parent),
        "--output-file",
        str(catalog_path),
        "--offset",
        str(max(0, int(arguments.get("offset") or 0))),
        "--limit",
        str(max(1, min(500, int(arguments.get("limit") or 200)))),
    ]
    query = arguments.get("query")
    module = arguments.get("module")
    access = arguments.get("access")
    if search and query:
        args.extend(["--query", str(query)])
    if search and module:
        args.extend(["--module", str(module)])
    if search and access:
        args.extend(["--access", str(access)])

    completed = subprocess.run(
        args,
        cwd=tc.REPO_ROOT,
        stdin=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        timeout=int(arguments.get("timeout_seconds") or 30),
        check=False,
    )
    stdout = (completed.stdout or "").strip()
    stderr = (completed.stderr or "").strip()
    if not stdout:
        raise tc.ToolchainError(
            "PLC symbol index returned no JSON output.",
            stdout=stdout,
            stderr=stderr,
            exit_code=completed.returncode,
        )
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise tc.ToolchainError(
            f"PLC symbol index returned invalid JSON: {exc}",
            stdout=stdout,
            stderr=stderr,
            exit_code=completed.returncode,
        ) from exc
    if stderr:
        data.setdefault("stderr", stderr)
    data.setdefault("process_exit_code", completed.returncode)
    if data.get("ok") and tc._CATALOG_WATCHER is not None:
        targets_file = Path(options["targets_path"])
        if not targets_file.is_absolute():
            targets_file = tc.REPO_ROOT / targets_file
        try:
            tc._CATALOG_WATCHER.register(targets_file.resolve(), project_file.parent.resolve(), catalog_path.resolve())
        except (OSError, ValueError, KeyError, TypeError) as exc:
            data.setdefault("warnings", []).append(f"Automatic catalog refresh could not start: {exc}")
    return data


def plc_list_variables(arguments: dict[str, Any]) -> dict[str, Any]:
    data = run_symbol_index(arguments, search=False)
    options = tc.resolve_call_options(arguments, default_target="arsim")
    return tc.wrap_result("plc_list_variables", "ListVariables", data, options["target"])


def plc_search_variables(arguments: dict[str, Any]) -> dict[str, Any]:
    data = run_symbol_index(arguments, search=True)
    options = tc.resolve_call_options(arguments, default_target="arsim")
    return tc.wrap_result("plc_search_variables", "SearchVariables", data, options["target"])


def plc_inspect_project(arguments: dict[str, Any]) -> dict[str, Any]:
    from br_plc_toolchain.project import inspect_project

    return inspect_project(
        project_path=str(arguments.get("project_path") or ""),
        config=str(arguments["config"]).strip() if arguments.get("config") else None,
        include_files=arguments.get("include_files") is True,
        check_integrity=(
            arguments.get("check_integrity") is not False
        ),
        repo_root=tc.REPO_ROOT,
    )


def plc_init_project_config(arguments: dict[str, Any]) -> dict[str, Any]:
    import project_init

    return project_init.init_project_config(
        project_path=str(arguments.get("project_path") or ""),
        template=str(arguments.get("template") or "arsim"),
        config=str(arguments["config"]).strip() if arguments.get("config") else None,
        ip=str(arguments["ip"]).strip() if arguments.get("ip") else None,
        target=str(arguments["target"]).strip() if arguments.get("target") else None,
        toolchain=str(arguments["toolchain"]).strip() if arguments.get("toolchain") else None,
        toolchains_path=arguments.get("toolchains_path"),
        overwrite=arguments.get("overwrite") is True,
        execute=arguments.get("execute") is True,
        repo_root=tc.REPO_ROOT,
    )
