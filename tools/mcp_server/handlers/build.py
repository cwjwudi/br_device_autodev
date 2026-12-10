"""MCP tool handlers for build."""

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


def plc_build_project(arguments: dict[str, Any]) -> dict[str, Any]:
    options = tc.resolve_call_options(arguments, default_target="arsim")
    target = options["target"]
    build_ruc = bool(arguments.get("build_ruc_package") or False)
    data = tc.run_plc_toolchain(
        "Build",
        target=target,
        project_path=options["project_path"],
        config=options["config"],
        targets_path=options["targets_path"],
        toolchain=options["toolchain"],
        toolchains_path=options["toolchains_path"],
        build_ruc_package=build_ruc,
        timeout_seconds=int(arguments.get("timeout_seconds") or 300),
    )
    return tc.wrap_result("plc_build_project", "Build", data, target)


def plc_describe_ruc_package(arguments: dict[str, Any]) -> dict[str, Any]:
    options = tc.resolve_call_options(arguments, default_target="arsim")
    target = options["target"]
    data = tc.run_plc_toolchain(
        "DescribePackage",
        target=target,
        project_path=options["project_path"],
        config=options["config"],
        targets_path=options["targets_path"],
        toolchain=options["toolchain"],
        toolchains_path=options["toolchains_path"],
        package_path=arguments.get("package_path"),
        timeout_seconds=int(arguments.get("timeout_seconds") or 30),
    )
    return tc.wrap_result("plc_describe_ruc_package", "DescribePackage", data, target)
