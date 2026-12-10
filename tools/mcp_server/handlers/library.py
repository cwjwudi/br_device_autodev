"""MCP tool handlers for library."""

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


def plc_find_library_for_symbol(arguments: dict[str, Any]) -> dict[str, Any]:
    options = tc.resolve_call_options(arguments, default_target="arsim")
    symbol = str(arguments.get("symbol") or "").strip()
    if not symbol:
        raise ValueError("symbol is required.")
    data = tc.run_library_manager(
        "find",
        options,
        symbol=symbol,
        timeout_seconds=int(arguments.get("timeout_seconds") or 60),
    )
    return tc.wrap_result("plc_find_library_for_symbol", "FindLibraryForSymbol", data, options["target"])


def plc_plan_project_library(arguments: dict[str, Any]) -> dict[str, Any]:
    options = tc.resolve_call_options(arguments, default_target="arsim")
    library = str(arguments.get("library") or "").strip()
    if not library:
        raise ValueError("library is required.")
    version = arguments.get("version")
    data = tc.run_library_manager(
        "plan",
        options,
        library=library,
        version=str(version) if version else None,
        timeout_seconds=int(arguments.get("timeout_seconds") or 60),
    )
    return tc.wrap_result("plc_plan_project_library", "PlanLibraryAdd", data, options["target"])


def plc_add_project_library(arguments: dict[str, Any]) -> dict[str, Any]:
    options = tc.resolve_call_options(arguments, default_target="arsim")
    library = str(arguments.get("library") or "").strip()
    if not library:
        raise ValueError("library is required.")
    version = arguments.get("version")
    execute = arguments.get("execute") is True
    timeout_seconds = int(arguments.get("timeout_seconds") or 300)
    data = tc.run_library_manager(
        "add",
        options,
        library=library,
        version=str(version) if version else None,
        execute=execute,
        timeout_seconds=min(timeout_seconds, 120),
    )

    additions = data.get("added_libraries") or []
    rebuild = arguments.get("rebuild") is not False
    if data.get("ok") and data.get("executed") and additions and rebuild:
        try:
            build = tc.run_plc_toolchain(
                "Build",
                target=options["target"],
                project_path=options["project_path"],
                config=options["config"],
                targets_path=options["targets_path"],
                toolchain=options["toolchain"],
                toolchains_path=options["toolchains_path"],
                timeout_seconds=timeout_seconds,
            )
        except Exception as exc:
            build = {"ok": False, "error": f"validation build could not complete: {exc}"}
        data["build"] = build
        data["validated_by_build"] = bool(build.get("ok"))
        if not build.get("ok"):
            transaction_id = data.get("transaction_id")
            try:
                rollback = tc.run_library_manager(
                    "rollback",
                    options,
                    transaction_id=str(transaction_id) if transaction_id else None,
                    timeout_seconds=60,
                )
            except Exception as exc:
                rollback = {"ok": False, "error": f"rollback could not complete: {exc}"}
            data["rollback"] = rollback
            data["ok"] = False
            data.setdefault("errors", []).append("Automation Studio validation build failed.")
            if not rollback.get("ok"):
                data["errors"].append("Automatic rollback also failed; inspect the transaction before editing the project.")
    elif data.get("ok") and data.get("executed") and additions:
        data["validated_by_build"] = False

    return tc.wrap_result("plc_add_project_library", "AddProjectLibrary", data, options["target"])
