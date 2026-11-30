from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
MCP_ROOT = REPO_ROOT / "tools" / "mcp_server"
for p in (str(SRC_ROOT), str(MCP_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from br_plc_toolchain.backends.pvi.models import PviTarget, VariableRef  # noqa: E402
from br_plc_toolchain.cli import (  # noqa: E402
    EXIT_CONFLICT,
    EXIT_OK,
    EXIT_POLICY,
    EXIT_VALIDATION,
    run_cli,
)
from br_plc_toolchain.services import RuntimePviService  # noqa: E402
import locks  # noqa: E402
import server as mcp_server  # noqa: E402
import toolchain  # noqa: E402


class _FakeWorker:
    def __init__(self, target: PviTarget) -> None:
        self.target = target
        self.running = True
        self.dirty = False
        self.values: dict[str, object] = {"Main:bAllowed": False, "Main:bBlocked": False}

    def start(self) -> None:
        self.running = True

    def close(self) -> None:
        self.running = False

    def call(self, operation: str, **kwargs):
        if operation == "health":
            return {"ok": True, "cpu_state": "RUN", "cpu_type": "AR000", "order_number": "AR000", "ar_version": "V4.93", "generation": 1}
        if operation == "list_tasks":
            return {"ok": True, "tasks": ["Main"]}
        if operation == "variable_info":
            ref: VariableRef = kwargs["ref"]
            return {"ok": True, "name": ref.canonical, "type": "BOOL", "readable": True, "writable": True}
        if operation == "read":
            ref = kwargs["ref"]
            return {"ok": True, "name": ref.canonical, "value": self.values.get(ref.canonical, False), "type": "BOOL"}
        if operation == "read_many":
            refs: list[VariableRef] = kwargs["refs"]
            return {
                "ok": True,
                "values": {r.canonical: {"value": self.values.get(r.canonical, False), "type": "BOOL"} for r in refs},
                "errors": {},
            }
        if operation == "write":
            ref = kwargs["ref"]
            val = kwargs["value"]
            self.values[ref.canonical] = val
            return {"ok": True, "name": ref.canonical, "value": val, "readback": val}
        raise AssertionError(f"Unexpected worker operation: {operation}")


def _create_minimal_as_project(root: Path, *, write_policy: str = "blacklist") -> Path:
    project_dir = root / "DemoPrj"
    (project_dir / "Physical" / "Config1" / "PC").mkdir(parents=True)
    (project_dir / "Logical" / "Main").mkdir(parents=True)

    (project_dir / "DemoPrj.apj").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<?AutomationStudio Version="4.12.5.95 SP" WorkingVersion="4.12"?>\n'
        '<Project Version="1.00.0" Edition="Standard" xmlns="http://br-automation.co.at/AS/Project">\n'
        '  <Communication />\n'
        '</Project>\n',
        encoding="utf-8",
    )
    (project_dir / "Physical" / "Physical.pkg").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<Physical xmlns="http://br-automation.co.at/AS/Physical">\n'
        '  <Objects>\n'
        '    <Object Type="Configuration">Config1</Object>\n'
        '  </Objects>\n'
        '</Physical>\n',
        encoding="utf-8",
    )
    (project_dir / "Physical" / "Config1" / "Config.pkg").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<Configuration xmlns="http://br-automation.co.at/AS/Configuration">\n'
        '  <Objects>\n'
        '    <Object Type="File">Hardware.hw</Object>\n'
        '    <Object Type="Cpu">PC</Object>\n'
        '  </Objects>\n'
        '</Configuration>\n',
        encoding="utf-8",
    )
    (project_dir / "Physical" / "Config1" / "Hardware.hw").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<Hardware xmlns="http://br-automation.co.at/AS/Hardware">\n'
        '  <Module Name="PC" Type="PC_any" Version="1.1.1.0">\n'
        '    <Parameter ID="SimulationIPAddress" Value="127.0.0.1" />\n'
        '  </Module>\n'
        '</Hardware>\n',
        encoding="utf-8",
    )
    (project_dir / "Physical" / "Config1" / "PC" / "Cpu.pkg").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<Cpu xmlns="http://br-automation.co.at/AS/Cpu">\n'
        '  <Objects>\n'
        '    <Object Type="File">Cpu.sw</Object>\n'
        '  </Objects>\n'
        '  <Configuration ModuleId="PC_any">\n'
        '    <AutomationRuntime Version="E4.93" />\n'
        '  </Configuration>\n'
        '</Cpu>\n',
        encoding="utf-8",
    )
    (project_dir / "Physical" / "Config1" / "PC" / "Cpu.sw").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<SwConfiguration CpuAddress="SL1" xmlns="http://br-automation.co.at/AS/SwConfiguration">\n'
        '  <TaskClass Name="Cyclic#1">\n'
        '    <Task Name="Main" Source="Main.prg" Memory="UserROM" Language="IEC" Debugging="true" />\n'
        '  </TaskClass>\n'
        '</SwConfiguration>\n',
        encoding="utf-8",
    )
    (project_dir / "Logical" / "Package.pkg").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<Package xmlns="http://br-automation.co.at/AS/Package">\n'
        '  <Objects>\n'
        '    <Object Type="Program" Language="IEC">Main</Object>\n'
        '  </Objects>\n'
        '</Package>\n',
        encoding="utf-8",
    )
    (project_dir / "Logical" / "Main" / "Main.prg").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<Program SubType="IEC" xmlns="http://br-automation.co.at/AS/Program">\n'
        '  <Files>\n'
        '    <File>Main.st</File>\n'
        '  </Files>\n'
        '</Program>\n',
        encoding="utf-8",
    )
    (project_dir / "Logical" / "Main" / "Main.st").write_text(
        "PROGRAM _CYCLIC\nEND_PROGRAM\n",
        encoding="utf-8",
    )

    config_payload = {
        "schema_version": 1,
        "project_path": "DemoPrj.apj",
        "config": "Config1",
        "toolchain": "as4_default",
        "target": "arsim",
        "targets": {
            "arsim": {
                "ip": "127.0.0.1",
                "role": "arsim",
                "allow_auto_download": True,
            },
            "prod": {
                "ip": "10.0.0.50",
                "role": "production",
                "allow_auto_download": False,
            },
        },
        "pvi": {
            "enabled": True,
            "write_policy": write_policy,
            "write_blacklist": ["Main:bBlocked", "*Safety*"],
            "write_whitelist": ["Main:bAllowed"],
        },
    }
    (project_dir / "br-auto-dev.json").write_text(
        json.dumps(config_payload, indent=2),
        encoding="utf-8",
    )
    return project_dir


class CliCoreTests(unittest.TestCase):
    def test_json_flag_works_before_and_after_subcommand_and_on_usage_error(self) -> None:
        code1, payload1, wants_json1 = run_cli(["--json", "--no-daemon", "report", "list", "--limit", "5"])
        self.assertEqual(code1, EXIT_OK)
        self.assertTrue(wants_json1)
        self.assertTrue(payload1["ok"])
        self.assertEqual(payload1["tool"], "plc_list_reports")
        self.assertEqual(payload1["execution_mode"], "direct")

        code2, payload2, wants_json2 = run_cli(["report", "list", "--limit", "5", "--no-daemon", "--json"])
        self.assertEqual(code2, EXIT_OK)
        self.assertTrue(wants_json2)
        self.assertTrue(payload2["ok"])

        # Usage error with --json still emits structured payload and exit code 2
        code3, payload3, wants_json3 = run_cli(["report", "show", "--json"])
        self.assertEqual(code3, EXIT_VALIDATION)
        self.assertTrue(wants_json3)
        self.assertFalse(payload3["ok"])
        self.assertEqual(payload3["error_code"], "CLI_USAGE_ERROR")

    def test_schema_validation_and_disabled_tool_blocking_are_reused(self) -> None:
        # Invalid report limit (>100) rejected by validation.py
        code, payload, _ = run_cli(["report", "list", "--limit", "999", "--no-daemon", "--json"])
        self.assertEqual(code, EXIT_VALIDATION)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error_code"], "CONFIGURATION_ERROR")
        self.assertTrue(payload.get("validation_errors"))

        # Explicit target required for target_change tool (arsim provision)
        code, payload, _ = run_cli(["arsim", "provision", "--execute", "--no-daemon", "--json"])
        self.assertEqual(code, EXIT_VALIDATION)
        self.assertFalse(payload["ok"])
        self.assertTrue(any(e["keyword"] == "explicitTarget" for e in payload.get("validation_errors", [])))

        # Disabled tool cannot be bypassed via `plc-cli call`
        code, payload, _ = run_cli(["call", "plc_write_pvi", "--args-json", "{}", "--no-daemon", "--json"])
        self.assertEqual(code, EXIT_POLICY)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error_code"], "TOOL_DISABLED")

    def test_readonly_commands_execute_against_as_project(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = _create_minimal_as_project(Path(tmp))

            code, payload, _ = run_cli(["inspect", "-p", str(project_dir), "--no-daemon", "--json"])
            self.assertEqual(code, EXIT_OK, payload)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["project"]["selected_config"], "Config1")

            code, payload, _ = run_cli(["init", "-p", str(project_dir), "--no-daemon", "--json"])
            self.assertEqual(code, EXIT_OK, payload)
            self.assertTrue(payload["ok"])
            self.assertFalse(payload.get("written", False))

            code, payload, _ = run_cli(["arsim", "list", "--no-daemon", "--json"])
            self.assertEqual(code, EXIT_OK, payload)
            self.assertTrue(payload["ok"])

    def test_write_policy_blacklist_production_and_execute_gate_enforced_with_audit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            project_dir = _create_minimal_as_project(tmp_path)
            audit_dir = tmp_path / "audit"
            lock_dir = tmp_path / "locks"

            from br_plc_toolchain.backends.pvi import PviSessionManager

            def _make_fake_service():
                return RuntimePviService(
                    manager=PviSessionManager(worker_factory=_FakeWorker),
                    discovery_root=tmp_path / "discovery",
                )

            with (
                patch.object(mcp_server, "AUDIT_DIR", audit_dir),
                patch.object(mcp_server, "LOCK_DIR", lock_dir),
                patch.object(toolchain, "_RUNTIME_SERVICE", None),
                patch("br_plc_toolchain.services.RuntimePviService", side_effect=_make_fake_service),
            ):
                # 1. Missing --execute on write is blocked by policy (exit code 3) + audited
                code, payload, _ = run_cli([
                    "runtime", "write",
                    "-p", str(project_dir),
                    "-t", "arsim",
                    "--name", "Main:bAllowed",
                    "--value", "true",
                    "--no-daemon", "--json",
                ])
                self.assertEqual(code, EXIT_POLICY, payload)
                self.assertFalse(payload["ok"])
                self.assertTrue(payload.get("audit"))

                # 2. Blacklisted variable rejected even with --execute
                code, payload, _ = run_cli([
                    "runtime", "write",
                    "-p", str(project_dir),
                    "-t", "arsim",
                    "--name", "Main:bBlocked",
                    "--value", "true",
                    "--execute",
                    "--no-daemon", "--json",
                ])
                self.assertEqual(code, EXIT_POLICY, payload)
                self.assertFalse(payload["ok"])
                self.assertIn("blacklist", str(payload.get("error", "")).lower())

                # 3. Production target permanently rejects writes even with --execute
                code, payload, _ = run_cli([
                    "runtime", "write",
                    "-p", str(project_dir),
                    "-t", "prod",
                    "--name", "Main:bAllowed",
                    "--value", "true",
                    "--execute",
                    "--no-daemon", "--json",
                ])
                self.assertEqual(code, EXIT_POLICY, payload)
                self.assertFalse(payload["ok"])

                # 4. Allowed variable on arsim succeeds with --execute and records audit
                code, payload, _ = run_cli([
                    "runtime", "write",
                    "-p", str(project_dir),
                    "-t", "arsim",
                    "--name", "Main:bAllowed",
                    "--value", "true",
                    "--execute",
                    "--no-daemon", "--json",
                ])
                self.assertEqual(code, EXIT_OK, payload)
                self.assertTrue(payload["ok"])
                self.assertTrue(payload.get("audit"))
                audit_files = list(audit_dir.rglob("*.json"))
                self.assertGreaterEqual(len(audit_files), 4)

    def test_lock_conflict_returns_exit_code_4(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            project_dir = _create_minimal_as_project(tmp_path)
            lock_dir = tmp_path / "locks"
            audit_dir = tmp_path / "audit"

            held = locks.acquire_lock("target:127.0.0.1", directory=lock_dir, metadata={"tool": "test"})
            try:
                with (
                    patch.object(mcp_server, "LOCK_DIR", lock_dir),
                    patch.object(mcp_server, "AUDIT_DIR", audit_dir),
                ):
                    code, payload, _ = run_cli([
                        "runtime", "write",
                        "-p", str(project_dir),
                        "-t", "arsim",
                        "--name", "Main:bAllowed",
                        "--value", "true",
                        "--execute",
                        "--no-daemon", "--json",
                    ])
                    self.assertEqual(code, EXIT_CONFLICT, payload)
                    self.assertEqual(payload.get("error_code"), "LOCK_CONFLICT")
            finally:
                held.release()

    def test_plc_cli_cmd_subprocess_smoke(self) -> None:
        cmd_path = REPO_ROOT / "plc-cli.cmd"
        self.assertTrue(cmd_path.is_file())
        env = dict(os.environ)
        env["BR_PLC_PYTHON"] = sys.executable
        completed = subprocess.run(
            ["cmd.exe", "/c", str(cmd_path), "report", "list", "--limit", "3", "--no-daemon", "--json"],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        parsed = json.loads(completed.stdout)
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["tool"], "plc_list_reports")


if __name__ == "__main__":
    unittest.main()
