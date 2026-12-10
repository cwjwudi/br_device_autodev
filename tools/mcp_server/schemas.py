from __future__ import annotations

from typing import Any


COMMON_PROPERTIES: dict[str, Any] = {
    "environment": {
        "type": "string",
        "description": "Deprecated; use project_path and target instead.",
    },
    "target": {
        "type": "string",
        "description": "Target name from the project configuration. Target-changing tools require an explicit target.",
        "minLength": 1,
    },
    "project_path": {
        "type": "string",
        "description": "Automation Studio .apj or project configuration directory; relative to the toolchain repository unless absolute. A br-auto-dev.json beside the .apj or one directory above supplies project settings.",
    },
    "config": {
        "type": "string",
        "description": "Automation Studio configuration name.",
    },
    "targets_path": {
        "type": "string",
        "description": "Explicit target configuration JSON path; project configuration is used by default.",
    },
    "toolchain": {
        "type": "string",
        "description": "Global AS4/AS6 toolchain id. Overrides project toolchain.",
        "minLength": 1,
    },
    "toolchains_path": {
        "type": "string",
        "description": "Global toolchain registry path. Local registry overrides the checked-in default when present.",
    },
    "timeout_seconds": {
        "type": "integer",
        "description": "Maximum seconds to wait for the local CLI command.",
        "minimum": 1,
    },
}

DOWNLOAD_REQUEST_ID = {
    "type": "string", "minLength": 1, "maxLength": 128,
    "pattern": r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$",
}

def object_schema(properties: dict[str, Any]) -> dict[str, Any]:
    merged = dict(COMMON_PROPERTIES)
    merged.update(properties)
    return {
        "type": "object",
        "properties": merged,
        "additionalProperties": False,
    }


def required_schema(schema: dict[str, Any], *required: str) -> dict[str, Any]:
    result = dict(schema)
    result["required"] = list(dict.fromkeys([*(schema.get("required") or []), *required]))
    return result


def build_schema(
    properties: dict[str, Any],
    *,
    require_execute: bool = False,
    require_timeout: bool = False,
) -> dict[str, Any]:
    merged = dict(COMMON_PROPERTIES)
    merged.update(properties)
    if require_execute:
        merged["execute"] = {
            "type": "boolean",
            "description": "Must be set to true to actually perform the gated action. Required for safety.",
        }
    if require_timeout:
        merged.setdefault(
            "timeout_seconds",
            {
                "type": "integer",
                "description": "Maximum seconds to wait for the local CLI command.",
                "minimum": 1,
            },
        )
    schema = {
        "type": "object",
        "properties": merged,
        "additionalProperties": False,
    }
    if require_execute:
        schema["required"] = ["execute"]
    return schema


RUNTIME_TARGET_PROPERTIES: dict[str, Any] = {
    "project_path": {
        "type": "string",
        "description": "Project directory or .apj whose br-auto-dev.json supplies target and PVI policy.",
    },
    "environment": {
        "type": "string",
        "description": "Deprecated; use project_path and target instead.",
    },
    "target": {
        "type": "string",
        "description": "Runtime target name created during online discovery.",
        "minLength": 1,
        "pattern": r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
    },
    "toolchain": {
        "type": "string",
        "description": "Global AS4/AS6 toolchain id. Overrides project toolchain.",
        "minLength": 1,
    },
    "toolchains_path": {
        "type": "string",
        "description": "Global toolchain registry path. Defaults to config/local/toolchains.json when present, otherwise config/toolchains/toolchains.json.",
    },
    "ip": {
        "type": "string",
        "description": "PLC/ARsim IP; required when first discovering a runtime target.",
        "minLength": 1,
    },
    "declared_role": {
        "type": "string",
        "description": "Explicit user declaration; omit for unknown read-only discovery.",
        "enum": ["dedicated_test_plc", "production", "arsim"],
    },
    "toolchain": {
        "type": "string",
        "description": "AS4/AS6 toolchain whose PVI DLL is used for the new runtime target.",
        "minLength": 1,
    },
    "toolchains_path": {
        "type": "string",
        "description": "Optional global toolchain registry path.",
    },
}


def runtime_schema(
    properties: dict[str, Any], *required: str, include_target: bool = True
) -> dict[str, Any]:
    merged = dict(RUNTIME_TARGET_PROPERTIES) if include_target else {}
    merged.update(properties)
    return {
        "type": "object",
        "properties": merged,
        "required": list(required),
        "additionalProperties": False,
    }


TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "plc_check_arsim_occupancy",
        "description": "Sample local ARsim address conflicts using p802 TCP/UDP occupancy rules; free is not a reservation.",
        "inputSchema": object_schema({"addresses": {"type": "array", "items": {"type": "string"}, "minItems": 1}}),
    },
    {
        "name": "plc_provision_arsim",
        "description": "Install the project's ARsim RUC into a new isolated working directory and start it on the configured free loopback IP. Optionally replaces an owned instance of the same project target when replace_existing=true, and can verify or ensure RUN mode.",
        "inputSchema": build_schema(
            {
                "replace_existing": {
                    "type": "boolean",
                    "description": "If true with execute=true, safely stop an existing registered ARsim instance owned by the same project and target on that IP before provisioning. Never stops external or other-project instances.",
                    "default": False,
                },
                "readiness": {
                    "type": "string",
                    "enum": ["listening", "runtime", "run"],
                    "description": "Readiness level required before returning. Defaults to listening; 'run' ensures the ARsim CPU reaches RUN mode (auto-warmstarting if in SERV).",
                    "default": "listening",
                },
                "ensure_run": {
                    "type": "boolean",
                    "description": "If true, automatically warmstart the ARsim instance once if it boots in SERV/SERVICE mode and wait until RUN.",
                    "default": False,
                },
            },
            require_execute=True,
            require_timeout=True,
        ),
    },
    {
        "name": "plc_manage_arsim",
        "description": "Manage codex-arsim instances registered in var/arsim/instances.json: list live status (read-only with execute=false), safely stop or restart owned instances with executable-path verification, or clean stopped codex-arsim directories.",
        "inputSchema": required_schema(
            build_schema(
                {
                    "action": {
                        "type": "string",
                        "description": "Lifecycle action to perform.",
                        "enum": ["list", "stop", "restart", "clean"],
                    },
                    "run_id": {
                        "type": "string",
                        "description": "Optional ARsim run_id to filter or target.",
                        "minLength": 1,
                    },
                    "keep_latest": {
                        "type": "integer",
                        "description": "When action='clean', number of newest stopped codex-arsim directories to retain.",
                        "minimum": 0,
                        "default": 2,
                    },
                },
                require_execute=True,
                require_timeout=True,
            ),
            "action",
            "execute",
        ),
    },
    {
        "name": "plc_inspect_project",
        "description": "Read-only parser and static integrity checker for an Automation Studio project (.apj, Physical.pkg, Config.pkg, Cpu.pkg, Cpu.sw, Hardware.hw, Logical packages/programs). Reports CPU/AR/SimulationIP, safety hardware presence, TaskClass topology, global declarations, and dangling/malformed XML issues without invoking BR.AS.Build.exe.",
        "inputSchema": required_schema(
            object_schema(
                {
                    "include_files": {
                        "type": "boolean",
                        "description": "Include each task's .prg source file list in the response. Defaults to false for compact output.",
                        "default": False,
                    },
                    "check_integrity": {
                        "type": "boolean",
                        "description": "Run static integrity checks (malformed XML, BOM/encoding errors, duplicate Package.pkg objects, missing referenced files, broken Cpu.sw task sources). Defaults to true.",
                        "default": True,
                    },
                }
            ),
            "project_path",
        ),
    },
    {
        "name": "plc_init_project_config",
        "description": "Auto-discover an Automation Studio .apj, Physical/Physical.pkg configurations, SimulationIPAddress, and matching toolchain to preview (execute=false) or write (execute=true) br-auto-dev.json.",
        "inputSchema": required_schema(
            build_schema(
                {
                    "template": {
                        "type": "string",
                        "description": "Target preset template for the generated br-auto-dev.json.",
                        "enum": ["arsim", "test_plc_whitelist", "test_plc_blacklist"],
                        "default": "arsim",
                    },
                    "ip": {
                        "type": "string",
                        "description": "Optional target IP override (defaults to discovered SimulationIPAddress or 127.0.0.1 for arsim).",
                        "minLength": 1,
                    },
                    "overwrite": {
                        "type": "boolean",
                        "description": "Allow overwriting an existing br-auto-dev.json when execute=true.",
                        "default": False,
                    },
                },
                require_execute=True,
            ),
            "project_path",
            "execute",
        ),
    },
    {
        "name": "plc_doctor",
        "description": "Check local Python, PowerShell, Automation Studio, PVITransfer, PVI Python dependency, target config, project/config, ARsim loader, and generated-output write access.",
        "inputSchema": object_schema({}),
    },
    {
        "name": "plc_validate_environment",
        "description": "Validate the project configuration, toolchain, and target without connecting to a PLC.",
        "inputSchema": object_schema({}),
    },
    {
        "name": "plc_list_reports",
        "description": "List compact metadata for historical JSON reports under var/reports without returning report bodies.",
        "inputSchema": object_schema(
            {
                "limit": {
                    "type": "integer",
                    "description": "Maximum number of newest reports to return.",
                    "minimum": 1,
                    "maximum": 100,
                    "default": 20,
                },
                "kind": {
                    "type": "string",
                    "description": "Optional report kind filter.",
                    "enum": ["all", "io_test", "verification", "closed_loop", "reset", "build", "other"],
                    "default": "all",
                },
                "status": {
                    "type": "string",
                    "description": "Optional pass/fail filter.",
                    "enum": ["all", "passed", "failed"],
                    "default": "all",
                },
            }
        ),
    },
    {
        "name": "plc_read_report_summary",
        "description": "Read a compact summary of one JSON report confined to var/reports. Does not return large logs or arbitrary report fields.",
        "inputSchema": required_schema(
            object_schema(
                {
                    "report_path": {
                        "type": "string",
                        "description": "Report filename or repository/report path returned by plc_list_reports.",
                        "minLength": 1,
                    },
                }
            ),
            "report_path",
        ),
    },
    {
        "name": "plc_build_project",
        "description": "Build the B&R Automation Studio project. Optionally generate a RUC package for download.",
        "inputSchema": build_schema(
            {
                "build_ruc_package": {
                    "type": "boolean",
                    "description": "If true, pass -buildRUCPackage to generate a RUC package for subsequent download.",
                    "default": False,
                },
            },
            require_timeout=True,
        ),
    },
    {
        "name": "plc_find_library_for_symbol",
        "description": "Find the trusted, locally installed Automation Studio libraries that declare a missing function, function block, type, constant, or C symbol.",
        "inputSchema": required_schema(
            object_schema(
                {
                    "symbol": {
                        "type": "string",
                        "description": "Exact unresolved symbol from Automation Studio build output, for example TcpOpen or AsTcpMcsType.",
                        "minLength": 1,
                    },
                }
            ),
            "symbol",
        ),
    },
    {
        "name": "plc_plan_project_library",
        "description": "Plan adding an installed Automation Studio library and its dependencies without modifying the project. Rejects ambiguous versions, incompatible Technology Packages, and Safety-related libraries.",
        "inputSchema": required_schema(
            object_schema(
                {
                    "library": {
                        "type": "string",
                        "description": "Exact Automation Studio library name, for example AsTCP.",
                        "minLength": 1,
                    },
                    "version": {
                        "type": "string",
                        "description": "Optional exact library or Technology Package version when more than one compatible candidate exists.",
                    },
                }
            ),
            "library",
        ),
    },
    {
        "name": "plc_add_project_library",
        "description": "Transactionally copy a trusted installed Automation Studio library and dependencies into Logical/Libraries, update Package.pkg, and rebuild by default. Requires execute=true and rolls back automatically when the validation build fails.",
        "inputSchema": required_schema(
            build_schema(
                {
                    "library": {
                        "type": "string",
                        "description": "Exact Automation Studio library name, for example AsTCP.",
                        "minLength": 1,
                    },
                    "version": {
                        "type": "string",
                        "description": "Optional exact library or Technology Package version.",
                    },
                    "rebuild": {
                        "type": "boolean",
                        "description": "Rebuild the project after adding the library and roll back on failure. Defaults to true.",
                        "default": True,
                    },
                },
                require_execute=True,
                require_timeout=True,
            ),
            "library",
            "execute",
        ),
    },
    {
        "name": "plc_start_arsim",
        "description": "Start or reuse an existing ARsim simulation instance. readiness=run ensures CPU RUN mode (auto-warmstarting from SERV if needed); readiness=application requires configured PLC status, bAlive, interface-version, and stage-marker checks.",
        "inputSchema": build_schema(
            {
                "start_wait_seconds": {
                    "type": "integer",
                    "description": "Seconds to wait after starting the ARsim loader before returning.",
                    "default": 3,
                    "minimum": 0,
                },
                "readiness": {
                    "type": "string",
                    "enum": ["process", "runtime", "run", "application"],
                    "description": "Readiness level required before returning. Defaults to process.",
                    "default": "process",
                },
                "ensure_run": {
                    "type": "boolean",
                    "description": "If true, automatically warmstart the ARsim instance once if it is in SERV/SERVICE mode and wait until RUN.",
                    "default": False,
                },
            },
            require_execute=True,
        ),
    },
    {
        "name": "plc_probe_target",
        "description": "Read-only probe of a configured B&R PLC/ARsim target via PVITransfer. Returns CPU type, AR version, PLC status, and log paths.",
        "inputSchema": object_schema({}),
    },
    {
        "name": "plc_describe_ruc_package",
        "description": "Read the metadata of a RUC package zip file: CPU type, AR version, config version, runtime type, etc.",
        "inputSchema": build_schema(
            {
                "package_path": {
                    "type": "string",
                    "description": "Optional path to the RUC package zip. Defaults to <project>/Binaries/<config>/<CPU>/RUCPackage/RUCPackage.zip.",
                },
            },
        ),
    },
    {
        "name": "plc_check_download",
        "description": "Run the download safety check without downloading. Compares the RUC package metadata with the target probe result.",
        "inputSchema": object_schema(
            {
                "package_path": {
                    "type": "string",
                    "description": "Optional RUC package zip path.",
                },
                "transfer_pil_path": {
                    "type": "string",
                    "description": "Optional Transfer.pil path.",
                },
                "force_arsim_download": {
                    "type": "boolean",
                    "description": "If true, allow only the explicit ARsim CPU/OrderNumber mismatch boundary. It never overrides role, production, reachability, AR version, RuntimeType, configuration, partition, or unknown-state failures.",
                    "default": False,
                },
                "bypass_download_safety": {
                    "type": "boolean",
                    "description": "Explicit ARsim-only bypass; never allowed on physical or production targets.",
                    "default": False,
                },
                "strict_download_check": {
                    "type": "boolean",
                    "description": "Optional strict metadata verification flag. Defaults to true for dedicated_test_plc (blocking CPU/AR/config/partition mismatches) and false for arsim.",
                },
            }
        ),
    },
    {
        "name": "plc_download_ruc",
        "description": "Download the RUC package after the server-side safety check passes. Generate a stable request_id before sending and use plc_get_download_result with that ID if the response is lost.",
        "inputSchema": build_schema(
            {
                "request_id": {
                    **DOWNLOAD_REQUEST_ID,
                    "description": "Caller-generated idempotency ID. Reuse only with identical arguments. Legacy calls may omit it and receive a server-generated ID.",
                },
                "timeout_seconds": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Optional shared download budget, including safety, transfer, verification and cleanup. Capped by config/defaults/base.json (60s for ARsim; 180s default / 30-300s configurable for dedicated_test_plc) and project download settings. Returns the effective value.",
                },
                "package_path": {
                    "type": "string",
                    "description": "Optional RUC package zip path.",
                },
                "transfer_pil_path": {
                    "type": "string",
                    "description": "Optional Transfer.pil path.",
                },
                "force_arsim_download": {
                    "type": "boolean",
                    "description": "If true with execute=true, allow an explicit ARsim target download even when the RUC package CPU/order does not match the probed ARsim CPU. Never applies to physical or production targets.",
                    "default": False,
                },
                "bypass_download_safety": {
                    "type": "boolean",
                    "description": "Explicit ARsim-only bypass; never allowed on physical or production targets.",
                    "default": False,
                },
                "strict_download_check": {
                    "type": "boolean",
                    "description": "Optional strict metadata verification flag. Defaults to true for dedicated_test_plc (blocking CPU/AR/config/partition mismatches) and false for arsim.",
                },
            },
            require_execute=True,
        ),
    },
    {
        "name": "plc_get_download_result",
        "description": "Look up one download by request_id. Read-only; reports process protection, transfer evidence, target probe and audit. Missing records are unknown.",
        "inputSchema": {
            "type": "object", "properties": {"request_id": DOWNLOAD_REQUEST_ID},
            "required": ["request_id"], "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "plc_verify_opcua",
        "description": "Read OPC UA validation nodes from the target. Returns values, types, and timestamps for each configured node.",
        "inputSchema": build_schema(
            {
                "opcua_node_ids": {
                    "type": "array",
                    "description": "Optional OPC UA node IDs to read. Overrides the selected target configuration whitelist.",
                    "items": {"type": "string"},
                },
            },
        ),
    },
    {
        "name": "plc_read_pvi",
        "description": "Read PLC variables via PVI using hilch/Pvi.py. ARsim and dedicated test PLC targets permit any explicitly named variable; other roles retain policy checks.",
        "inputSchema": object_schema(
            {
                "pvi_variables": {
                    "type": "array",
                    "description": "Optional PVI variable specs. Examples: gstHmi.stOutputs.diSImage, SVG:strTransform, ns=5;s=::SVG:strTransform.",
                    "items": {"type": "string"},
                }
            }
        ),
    },
    {
        "name": "plc_read_pvi_batch",
        "description": "Read up to 128 explicitly named PLC variables in one compact request. Runtime uses the persistent PVI worker; legacy is retained only for compatibility.",
        "inputSchema": object_schema(
            {
                "backend": {"type": "string", "enum": ["runtime", "legacy"], "default": "runtime"},
                "ip": {"type": "string", "minLength": 1},
                "declared_role": {"type": "string", "enum": ["dedicated_test_plc", "production", "arsim"]},
                "variables": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 128,
                    "items": {"type": "string", "minLength": 1},
                },
            }
        ),
    },
    {
        "name": "plc_read_logger",
        "description": "Read a PLC/AR logger module directly through PVITransfer Logger (enabled at project level via logger.enabled=true; Safety modules blocked). Returns report/log paths and a compact summary, defaults to .csvx.",
        "inputSchema": object_schema(
            {
                "ip": {
                    "type": "string",
                    "description": "Optional target IP address for runtime-discovered targets without a project configuration.",
                },
                "logger_type": {
                    "type": "string",
                    "description": "Logger module type, for example System, User, Connectivity, or Named.",
                    "default": "System",
                },
                "logger_name": {
                    "type": "string",
                    "description": "Logger module name, for example $arlogsys, $arlogusr, $arlogconn, or $motion.",
                    "default": "$arlogsys",
                },
                "format": {
                    "type": "string",
                    "description": "Output format. Supported values: .csvx (default), .html, .arl, .logpkg.",
                    "default": ".csvx",
                    "enum": [".csvx", ".html", ".arl", ".logpkg"],
                },
                "output_path": {
                    "type": "string",
                    "description": "Optional output file or directory. Must stay inside the repository. Defaults to var/logger/.",
                },
                "severity": {
                    "type": "string",
                    "description": "Optional comma-separated severity filter for .csvx summary (e.g. Error,Warning).",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum parsed .csvx summary entries to return.",
                    "default": 20,
                    "minimum": 1,
                    "maximum": 200,
                },
                "order": {
                    "type": "string",
                    "description": "Order of .csvx summary entries.",
                    "default": "newest",
                    "enum": ["newest", "oldest"],
                },
                "keep_temp_files": {
                    "type": "boolean",
                    "description": "Keep intermediate .pil and .pvitransfer.log files after a successful read.",
                    "default": False,
                },
                "mode": {
                    "type": "string",
                    "description": "Read mode: 'single' for one module (default) or 'aggregate' to pull System/User/Motion/Fieldbus and merge filtered events.",
                    "enum": ["single", "aggregate"],
                    "default": "single",
                },
                "modules": {
                    "type": "array",
                    "description": "Optional logger module list for mode='aggregate' (e.g. ['System/$arlogsys', 'Motion/$motion']). Safety modules are always blocked.",
                    "items": {"type": "string", "minLength": 1},
                },
                "min_severity": {
                    "type": "string",
                    "description": "Minimum severity threshold for mode='aggregate'.",
                    "enum": ["info", "warning", "error"],
                    "default": "warning",
                },
                "since_minutes": {
                    "type": "number",
                    "description": "Optional lookback window in minutes for mode='aggregate'.",
                    "minimum": 0,
                },
                "max_entries": {
                    "type": "integer",
                    "description": "Maximum merged events to return in mode='aggregate' (default 50, max 200).",
                    "minimum": 1,
                    "maximum": 200,
                    "default": 50,
                },
            }
        ),
    },
    {
        "name": "plc_write_pvi",
        "description": "Write any PVI-writable variable on ARsim or a dedicated test PLC. Requires execute=true; production and unknown targets remain denied.",
        "inputSchema": required_schema(
            build_schema(
                {
                    "writes": {
                        "type": "array",
                        "description": "Write objects such as {\"variable\":\"LQR:bLqrEnable\",\"value\":true}. Every variable must pass the PVI write policy.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "variable": {"type": "string"},
                                "value": {},
                            },
                            "required": ["variable", "value"],
                            "additionalProperties": False,
                        },
                        "minItems": 1,
                    },
                },
                require_execute=True,
                require_timeout=True,
            ),
            "writes",
        ),
    },
    {
        "name": "plc_run_arsim_closed_loop",
        "description": "Run the standard ARsim closed loop: build RUC package, start ARsim, probe, describe package, safety check, optional explicit download, and verification report.",
        "inputSchema": build_schema(
            {
                "bypass_download_safety": {
                    "type": "boolean",
                    "description": "Skip optional RUC compatibility checks for the ARsim closed-loop download.",
                    "default": False,
                },
                "force_arsim_download": {
                    "type": "boolean",
                    "description": "Deprecated alias for bypass_download_safety.",
                    "default": False,
                },
            },
            require_execute=True,
            require_timeout=True,
        ),
    },
    {
        "name": "plc_run_verification_suite",
        "description": "Run feedback verification and write a unified report. OPC UA is attempted first; PVI is used as a fallback.",
        "inputSchema": object_schema({}),
    },
    {
        "name": "plc_run_io_test_case",
        "description": "Run one PLC IO test case from a suite: reset, access-policy-gated PVI writes, settle, readback, checks, and restore.",
        "inputSchema": required_schema(
            build_schema(
                {
                    "suite_path": {
                        "type": "string",
                        "description": "Path to a PLC IO test suite JSON file.",
                        "default": "tests\\plc\\lqr_io_tests.json",
                    },
                    "case_name": {
                        "type": "string",
                        "description": "Name of the test case to run.",
                    },
                    "settle_ms": {
                        "type": "integer",
                        "description": "Default milliseconds to wait after writes when the case does not override settle_ms.",
                        "minimum": 0,
                        "default": 100,
                    },
                },
                require_execute=True,
                require_timeout=True,
            ),
            "case_name",
        ),
    },
    {
        "name": "plc_run_test_suite",
        "description": "Run a full PLC IO test suite and write a report with per-case writes, readback, checks, and restore results.",
        "inputSchema": build_schema(
            {
                "suite_path": {
                    "type": "string",
                    "description": "Path to a PLC IO test suite JSON file.",
                    "default": "tests\\plc\\lqr_io_tests.json",
                },
                "settle_ms": {
                    "type": "integer",
                    "description": "Default milliseconds to wait after writes when cases do not override settle_ms.",
                    "minimum": 0,
                    "default": 100,
                },
            },
            require_execute=True,
            require_timeout=True,
        ),
    },
    {
        "name": "plc_reset_test_harness",
        "description": "Restore/reset the PLC test harness using pvi.restore_writes. Requires execute=true and refuses production targets.",
        "inputSchema": build_schema(
            {
                "suite_path": {
                    "type": "string",
                    "description": "Optional suite path used only for report context.",
                    "default": "tests\\plc\\lqr_io_tests.json",
                },
            },
            require_execute=True,
            require_timeout=True,
        ),
    },
    {
        "name": "plc_get_target_config",
        "description": "Read the configured target entry, OPC UA whitelist, and PVI whitelist for a target.",
        "inputSchema": object_schema({}),
    },
    {
        "name": "plc_list_targets",
        "description": "List configured PLC/ARsim targets with IP, role, and automatic-download permission.",
        "inputSchema": object_schema({}),
    },
    {
        "name": "plc_list_environments",
        "description": "Deprecated; named environments are no longer supported.",
        "inputSchema": object_schema({}),
    },
    {
        "name": "plc_list_variables",
        "description": "Page through the complete project variable catalog cached in .br-auto-dev; changes refresh it while the server runs and are checked on each query. Fresh build artifacts are preferred; MCP responses are bounded.",
        "inputSchema": object_schema(
            {
                "offset": {"type": "integer", "minimum": 0, "default": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 500, "default": 200},
            }
        ),
    },
    {
        "name": "plc_search_variables",
        "description": "Search the full project variable catalog cached in .br-auto-dev. Changes refresh it while the server runs and are checked on each query. Results retain source, confidence, provenance, and warnings.",
        "inputSchema": object_schema(
            {
                "query": {
                    "type": "string",
                    "description": "Free-text search over variable name, task/module, PVI name, OPC UA node, type, and source path.",
                },
                "module": {
                    "type": "string",
                    "description": "Optional task/module name, for example LQR or SVG.",
                },
                "access": {
                    "type": "string",
                    "description": "Filter by configured catalog entries, not live PVI permissions; accessible variables may be omitted.",
                    "enum": ["read", "write"],
                },
                "offset": {"type": "integer", "minimum": 0, "default": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 500, "default": 200},
            }
        ),
    },
    {
        "name": "plc_list_toolchains",
        "description": "List configured AS4/AS6 toolchains, selected paths, PVI family and local availability.",
        "inputSchema": object_schema({}),
    },
    {
        "name": "plc_get_toolchain",
        "description": "Resolve one global AS4/AS6 toolchain and return its compiler, libraries and PVI paths.",
        "inputSchema": object_schema({}),
    },
    {
        "name": "plc_discover_runtime_target",
        "description": "Connect through persistent PVI without source code or a policy file. Unknown physical targets are read-only; test roles must be explicitly declared.",
        "inputSchema": runtime_schema({}),
    },
    {
        "name": "plc_runtime_health",
        "description": "Return persistent PVI Manager, CPU, runtime, license and cache status.",
        "inputSchema": runtime_schema({}, "target"),
    },
    {
        "name": "plc_save_runtime_target",
        "description": "Explicitly persist an already loaded ephemeral target under Git-ignored config/local. Never performed automatically.",
        "inputSchema": runtime_schema(
            {
                "filename": {
                    "type": "string",
                    "pattern": "^[a-z0-9][a-z0-9_.-]*\\.json$",
                },
                "overwrite": {"type": "boolean", "default": False},
                "execute": {"type": "boolean"},
            },
            "target", "filename", "execute",
        ),
    },
    {
        "name": "plc_list_runtime_tasks",
        "description": "List tasks from the running PLC image through PVI, independent of local source code.",
        "inputSchema": runtime_schema({}, "target"),
    },
    {
        "name": "plc_list_runtime_variables",
        "description": "Scan online task or global variable names through PVI, then return a bounded page. Uses a 30-second per-(scope, task) in-memory cache so paging does not repeat full scans; pass refresh=true to force a fresh scan. Pattern is a case-sensitive glob, not a regex.",
        "inputSchema": runtime_schema(
            {
                "scope": {"type": "string", "enum": ["task", "global"], "default": "task"},
                "task": {"type": "string"},
                "pattern": {"type": "string", "default": "*"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 5000, "default": 200},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
                "refresh": {
                    "type": "boolean",
                    "description": "Force a fresh PVI variable scan instead of using the 30-second cache.",
                    "default": False,
                },
            },
            "target",
        ),
    },
    {
        "name": "plc_get_runtime_variable_info",
        "description": "Read online PVI type, access rights and metadata for a discovered variable. Pass expand=true to expand structure or array variables into leaf variable paths.",
        "inputSchema": runtime_schema(
            {
                "scope": {"type": "string", "enum": ["task", "global"], "default": "task"},
                "task": {"type": "string"},
                "name": {"type": "string", "minLength": 1},
                "expand": {
                    "type": "boolean",
                    "description": "Expand structure or array members into leaf variable paths.",
                    "default": False,
                },
                "max_depth": {
                    "type": "integer",
                    "description": "Maximum nesting depth when expand=true.",
                    "minimum": 1,
                    "maximum": 16,
                    "default": 3,
                },
                "max_fields": {
                    "type": "integer",
                    "description": "Maximum leaf fields returned when expand=true.",
                    "minimum": 1,
                    "maximum": 512,
                    "default": 128,
                },
            },
            "target", "name",
        ),
    },
    {
        "name": "plc_read_runtime_variable",
        "description": "Read an online PVI variable. Missing external policy defaults to safe read-only discovery.",
        "inputSchema": runtime_schema(
            {
                "scope": {"type": "string", "enum": ["task", "global"], "default": "task"},
                "task": {"type": "string"},
                "name": {"type": "string", "minLength": 1},
            },
            "target", "name",
        ),
    },
    {
        "name": "plc_start_pvi_trace",
        "description": "Start a read-only asynchronous Runtime PVI trace for up to 128 explicitly named variables (minimum 20 ms interval). Data is retained locally and queried by trace id.",
        "inputSchema": runtime_schema(
            {
                "variables": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 128,
                    "items": {"type": "string", "minLength": 1},
                },
                "duration_seconds": {"type": "integer", "minimum": 1, "maximum": 600, "default": 30},
                "interval_ms": {"type": "integer", "minimum": 20, "default": 500},
                "sampling_mode": {
                    "type": "string",
                    "enum": ["auto", "cyclic_push", "async_batch", "polling_fast"],
                    "default": "auto",
                },
            },
            "variables",
        ),
    },
    {
        "name": "plc_get_pvi_trace_status",
        "description": "Return a compact status summary for a Runtime PVI trace.",
        "inputSchema": runtime_schema(
            {"trace_id": {"type": "string", "pattern": "^trace-[A-Za-z0-9-]+$"}},
            "trace_id",
        ),
    },
    {
        "name": "plc_read_pvi_trace",
        "description": "Read a bounded time range from a Runtime PVI trace as compact columnar rows.",
        "inputSchema": runtime_schema(
            {
                "trace_id": {"type": "string", "pattern": "^trace-[A-Za-z0-9-]+$"},
                "from_ms": {"type": "integer", "minimum": 0, "default": 0},
                "to_ms": {"type": "integer", "minimum": 0},
                "max_samples": {"type": "integer", "minimum": 1, "maximum": 30000, "default": 1000},
                "downsample": {"type": "integer", "minimum": 1, "default": 1},
            },
            "trace_id",
        ),
    },
    {
        "name": "plc_stop_pvi_trace",
        "description": "Stop a Runtime PVI trace and return its final compact summary. Idempotent for completed traces.",
        "inputSchema": runtime_schema(
            {"trace_id": {"type": "string", "pattern": "^trace-[A-Za-z0-9-]+$"}},
            "trace_id",
        ),
    },
    {
        "name": "plc_open_test_session",
        "description": "Open a legacy expiring read-write session. Trusted ARsim and dedicated test PLC writes no longer require a session.",
        "inputSchema": runtime_schema(
            {
                "ttl_minutes": {"type": "integer", "minimum": 1, "maximum": 480, "default": 60},
                "execute": {"type": "boolean"},
            },
            "target", "execute",
        ),
    },
    {
        "name": "plc_close_test_session",
        "description": "Close a temporary runtime PVI test session immediately.",
        "inputSchema": runtime_schema(
            {"session_id": {"type": "string", "minLength": 1}},
            "session_id",
        ),
    },
    {
        "name": "plc_write_runtime_variable",
        "description": "Write a discovered variable under the project PVI policy; requires execute=true.",
        "inputSchema": runtime_schema(
            {
                "scope": {"type": "string", "enum": ["task", "global"], "default": "task"},
                "task": {"type": "string"},
                "name": {"type": "string", "minLength": 1},
                "value": {},
                "session_id": {"type": "string"},
                "execute": {"type": "boolean"},
            },
            "target", "name", "value", "execute",
        ),
    },
    {
        "name": "plc_write_pvi_batch",
        "description": "Preflight-validate and write up to 20 PLC variables in one policy-enforced Runtime PVI batch with unified readback verification. Any preflight failure rejects the entire batch before writing. Requires explicit target and execute=true; production is permanently denied.",
        "inputSchema": runtime_schema(
            {
                "writes": {
                    "type": "array",
                    "description": "Up to 20 write objects such as {\"variable\":\"Main:bStart\",\"value\":true}. Whole-structure writes are rejected.",
                    "minItems": 1,
                    "maxItems": 20,
                    "items": {
                        "type": "object",
                        "properties": {
                            "variable": {"type": "string", "minLength": 1},
                            "value": {},
                        },
                        "required": ["variable", "value"],
                        "additionalProperties": False,
                    },
                },
                "readback_wait_ms": {
                    "type": "integer",
                    "description": "Milliseconds to pump PVI events once after all writes before reading back values.",
                    "minimum": 0,
                    "maximum": 5000,
                    "default": 50,
                },
                "session_id": {"type": "string"},
                "execute": {
                    "type": "boolean",
                    "description": "Must be set to true to perform the batch write.",
                },
            },
            "target", "writes", "execute",
        ),
    },
    {
        "name": "plc_control_runtime",
        "description": "Trigger a policy-checked PLC/ARsim Warmstart or Coldstart via PVI (with controlled PVITransfer fallback), clear cached PVI objects, and wait for runtime recovery. Requires execute=true; production is permanently denied.",
        "inputSchema": runtime_schema(
            {
                "action": {
                    "type": "string",
                    "description": "Runtime restart action.",
                    "enum": ["warmstart", "coldstart"],
                },
                "execute": {
                    "type": "boolean",
                    "description": "Must be set to true to perform the restart.",
                },
                "timeout_seconds": {
                    "type": "integer",
                    "description": "Maximum seconds to wait for target recovery after restart.",
                    "minimum": 1,
                    "maximum": 180,
                    "default": 30,
                },
            },
            "target", "action", "execute",
        ),
    },
]


TOOL_RISK_LEVELS: dict[str, str] = {
    "plc_check_arsim_occupancy": "readonly",
    "plc_provision_arsim": "target_change",
    "plc_manage_arsim": "target_change",
    "plc_inspect_project": "readonly",
    "plc_init_project_config": "project_write",
    "plc_doctor": "readonly",
    "plc_validate_environment": "readonly",
    "plc_list_reports": "readonly",
    "plc_read_report_summary": "readonly",
    "plc_add_project_library": "project_write",
    "plc_build_project": "local_write",
    "plc_check_download": "local_write",
    "plc_describe_ruc_package": "readonly",
    "plc_download_ruc": "target_change",
    "plc_get_download_result": "readonly",
    "plc_find_library_for_symbol": "readonly",
    "plc_get_target_config": "readonly",
    "plc_list_environments": "readonly",
    "plc_list_toolchains": "readonly",
    "plc_get_toolchain": "readonly",
    "plc_list_targets": "readonly",
    "plc_list_variables": "local_write",
    "plc_plan_project_library": "readonly",
    "plc_probe_target": "local_write",
    "plc_read_logger": "local_write",
    "plc_read_pvi": "local_write",
    "plc_read_pvi_batch": "readonly",
    "plc_reset_test_harness": "target_change",
    "plc_run_arsim_closed_loop": "target_change",
    "plc_run_io_test_case": "target_change",
    "plc_run_test_suite": "target_change",
    "plc_run_verification_suite": "local_write",
    "plc_search_variables": "local_write",
    "plc_start_arsim": "target_change",
    "plc_verify_opcua": "local_write",
    "plc_write_pvi": "target_change",
    "plc_discover_runtime_target": "local_write",
    "plc_save_runtime_target": "project_write",
    "plc_runtime_health": "readonly",
    "plc_list_runtime_tasks": "readonly",
    "plc_list_runtime_variables": "readonly",
    "plc_get_runtime_variable_info": "readonly",
    "plc_read_runtime_variable": "readonly",
    "plc_start_pvi_trace": "local_write",
    "plc_get_pvi_trace_status": "readonly",
    "plc_read_pvi_trace": "readonly",
    "plc_stop_pvi_trace": "local_write",
    "plc_open_test_session": "target_change",
    "plc_close_test_session": "local_write",
    "plc_write_runtime_variable": "target_change",
    "plc_write_pvi_batch": "target_change",
    "plc_control_runtime": "target_change",
}

TOOL_BACKENDS: dict[str, str] = {
    "plc_check_arsim_occupancy": "p802 occupancy sampler",
    "plc_provision_arsim": "PVITransfer offline commissioning",
    "plc_manage_arsim": "ARsim registry & process manager",
    "plc_inspect_project": "project/topology.py",
    "plc_init_project_config": "project_init.py",
    "plc_doctor": "MCP native diagnostics",
    "plc_validate_environment": "MCP native diagnostics",
    "plc_list_reports": "MCP native report index",
    "plc_read_report_summary": "MCP native report summary",
    "plc_add_project_library": "as_library_manager.py add + Build",
    "plc_build_project": "Build",
    "plc_check_download": "CheckDownload",
    "plc_describe_ruc_package": "DescribePackage",
    "plc_download_ruc": "Download",
    "plc_get_download_result": "Download operation journal",
    "plc_find_library_for_symbol": "as_library_manager.py find",
    "plc_get_target_config": "GetTargetConfig",
    "plc_list_environments": "MCP native",
    "plc_list_toolchains": "structured config",
    "plc_get_toolchain": "structured config",
    "plc_list_targets": "ListTargets",
    "plc_list_variables": "plc_symbol_index.py",
    "plc_plan_project_library": "as_library_manager.py plan",
    "plc_probe_target": "Probe",
    "plc_read_logger": "ReadLogger",
    "plc_read_pvi": "ReadPvi",
    "plc_read_pvi_batch": "persistent PVI runtime or legacy ReadPvi adapter",
    "plc_reset_test_harness": "ResetTestHarness",
    "plc_run_arsim_closed_loop": "RunArsimClosedLoop",
    "plc_run_io_test_case": "RunIoTestCase",
    "plc_run_test_suite": "RunTestSuite",
    "plc_run_verification_suite": "RunVerificationSuite",
    "plc_search_variables": "plc_symbol_index.py",
    "plc_start_arsim": "StartArsim",
    "plc_verify_opcua": "VerifyOpcUa",
    "plc_write_pvi": "WritePvi",
    "plc_discover_runtime_target": "persistent PVI runtime",
    "plc_save_runtime_target": "structured config",
    "plc_runtime_health": "persistent PVI runtime",
    "plc_list_runtime_tasks": "persistent PVI runtime",
    "plc_list_runtime_variables": "persistent PVI runtime",
    "plc_get_runtime_variable_info": "persistent PVI runtime",
    "plc_read_runtime_variable": "persistent PVI runtime",
    "plc_start_pvi_trace": "Runtime PVI TraceManager",
    "plc_get_pvi_trace_status": "Runtime PVI TraceManager",
    "plc_read_pvi_trace": "Runtime PVI TraceManager",
    "plc_stop_pvi_trace": "Runtime PVI TraceManager",
    "plc_open_test_session": "runtime test-session policy",
    "plc_close_test_session": "runtime test-session policy",
    "plc_write_runtime_variable": "persistent PVI runtime + policy",
    "plc_write_pvi_batch": "persistent PVI runtime + policy",
    "plc_control_runtime": "persistent PVI runtime + policy",
}

CONFIRMATION_REQUIRED_RISK_LEVELS = {"project_write", "target_change"}
EXPLICIT_TARGET_RISK_LEVELS = {"target_change"}


for definition in TOOL_DEFINITIONS:
    risk_level = TOOL_RISK_LEVELS.get(definition["name"])
    if risk_level is None:
        continue
    definition["annotations"] = {
        "readOnlyHint": risk_level == "readonly",
        "destructiveHint": risk_level in CONFIRMATION_REQUIRED_RISK_LEVELS,
        "idempotentHint": risk_level == "readonly",
        "openWorldHint": False,
    }
    definition["_meta"] = {
        "br-automation/riskLevel": risk_level,
        "br-automation/backend": TOOL_BACKENDS.get(definition["name"]),
    }
