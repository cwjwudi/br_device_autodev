"""MCP tool handlers for download."""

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


def plc_check_download(arguments: dict[str, Any]) -> dict[str, Any]:
    options = tc.resolve_call_options(arguments, default_target="arsim")
    target = options["target"]
    data = tc.run_plc_toolchain(
        "CheckDownload",
        target=target,
        project_path=options["project_path"],
        config=options["config"],
        targets_path=options["targets_path"],
        toolchain=options["toolchain"],
        toolchains_path=options["toolchains_path"],
        package_path=arguments.get("package_path"),
        transfer_pil_path=arguments.get("transfer_pil_path"),
        force_arsim_download=arguments.get("force_arsim_download") is True,
        bypass_download_safety=arguments.get("bypass_download_safety") is True,
        timeout_seconds=int(arguments.get("timeout_seconds") or 90),
    )
    return tc.wrap_result("plc_check_download", "CheckDownload", data, target)


def plc_download_ruc(arguments: dict[str, Any]) -> dict[str, Any]:
    from br_plc_toolchain.services.runtime_pvi import validate_target_name

    started = tc.download.RECEIVED_AT.get() or time.monotonic()
    options = tc.resolve_call_options(arguments, default_target="arsim", require_explicit_target=True)
    target = validate_target_name(options["target"])
    project, _ = tc.load_project_config(options["project_path"], tc.REPO_ROOT)
    timeout = tc.download.download_timeout(project, arguments.get("timeout_seconds"))
    operation_id = tc._CURRENT_OPERATION_ID.get() or uuid.uuid4().hex
    tc.download_recovery.bind(operation_id, timeout, started + timeout)
    data = tc.run_plc_toolchain(
        "Download",
        target=target,
        project_path=options["project_path"],
        config=options["config"],
        targets_path=options["targets_path"],
        toolchain=options["toolchain"],
        toolchains_path=options["toolchains_path"],
        package_path=arguments.get("package_path"),
        transfer_pil_path=arguments.get("transfer_pil_path"),
        execute=arguments.get("execute") is True,
        force_arsim_download=arguments.get("force_arsim_download") is True,
        bypass_download_safety=arguments.get("bypass_download_safety") is True,
        timeout_seconds=timeout,
        download_deadline=started + timeout,
        operation_id=operation_id,
    )
    data["effective_timeout_seconds"] = timeout
    return tc.wrap_result("plc_download_ruc", "Download", data, target)
