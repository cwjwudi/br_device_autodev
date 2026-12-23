"""Unit tests for Stage 2 CLI skeleton."""

from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout

from br_plc_toolchain.cli import build_parser, main, make_envelope, render_text, split_var_assignment
from br_plc_toolchain.errors import EXIT_CODES, PlcError, exit_code_for


class TestCliSkeleton(unittest.TestCase):
    def _run(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_global_options_any_position(self) -> None:
        rc1, out1, _ = self._run(["--json", "var", "write", "x=1", "--ip", "192.0.2.10"])
        rc2, out2, _ = self._run(["var", "--json", "write", "x=1", "--ip", "192.0.2.10"])
        rc3, out3, _ = self._run(["var", "write", "x=1", "--ip", "192.0.2.10", "--json"])
        self.assertEqual((rc1, rc2, rc3), (3, 3, 3))
        self.assertEqual(out1, out2)
        self.assertEqual(out2, out3)
        payload = json.loads(out1)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["command"], "var write")
        self.assertEqual(payload["error"]["code"], "POLICY_DENIED")

    def test_global_project_and_ip_positions(self) -> None:
        p = build_parser()
        ns1 = p.parse_args(["-p", "C:/proj", "--ip", "127.0.0.2", "plc", "info"])
        ns2 = p.parse_args(["plc", "info", "-p", "C:/proj", "--ip", "127.0.0.2"])
        self.assertEqual(ns1.project, "C:/proj")
        self.assertEqual(ns2.project, "C:/proj")
        self.assertEqual(ns1.ip, "127.0.0.2")
        self.assertEqual(ns2.ip, "127.0.0.2")

        ns_build = p.parse_args(["build", "-p", "C:/proj", "--as-version", "4.10", "--sim", "--ruc", "--wait-lock", "300"])
        self.assertEqual(ns_build.as_version, "4.10")
        self.assertTrue(ns_build.sim)
        self.assertTrue(ns_build.ruc)
        self.assertEqual(ns_build.wait_lock, 300.0)

    def test_bogus_command_exit_2(self) -> None:
        rc, _, err = self._run(["bogus"])
        self.assertEqual(rc, 2)
        self.assertIn("error[USAGE]:", err)

    def test_missing_subcommand_exit_2(self) -> None:
        rc, out, _ = self._run(["var", "--json"])
        self.assertEqual(rc, 2)
        payload = json.loads(out)
        self.assertEqual(payload["error"]["code"], "USAGE")

    def test_version_json_and_text(self) -> None:
        rc, out, _ = self._run(["--version", "--json"])
        self.assertEqual(rc, 0)
        payload = json.loads(out)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["command"], "version")
        self.assertEqual(payload["data"]["version"], "1.0.0a1")

        rc_txt, out_txt, _ = self._run(["--version"])
        self.assertEqual(rc_txt, 0)
        self.assertIn("1.0.0a1", out_txt)

    def test_error_exit_code_mapping(self) -> None:
        expected = {
            "BUILD_FAILED": 1,
            "SIM_LOADER_EXITED": 1,
            "NOT_IMPLEMENTED": 1,
            "USAGE": 2,
            "PROJECT_NOT_FOUND": 2,
            "POLICY_DENIED": 3,
            "BUILD_BUSY": 4,
            "SIM_IP_OCCUPIED": 4,
            "PVI_UNREACHABLE": 5,
            "DAEMON_FAILED": 6,
        }
        for code, rc in expected.items():
            self.assertEqual(exit_code_for(code), rc)
            self.assertEqual(PlcError(code, "msg").exit_code, rc)
        self.assertGreaterEqual(len(EXIT_CODES), 20)

    def test_envelope_format(self) -> None:
        e_ok = make_envelope(ok=True, command="plc info", data={"a": 1})
        self.assertNotIn("warnings", e_ok)
        self.assertEqual(e_ok, {"ok": True, "command": "plc info", "data": {"a": 1}})

        e_warn = make_envelope(ok=True, command="build", data={}, warnings=["w1"])
        self.assertEqual(e_warn["warnings"], ["w1"])

        e_err = make_envelope(ok=False, command="var read", error={"code": "READ_FAILED", "message": "x"}, data={"values": {}})
        self.assertEqual(e_err["data"], {"values": {}})

    def test_split_var_assignment(self) -> None:
        self.assertEqual(split_var_assignment("x=1"), ("x", "1"))
        self.assertEqual(split_var_assignment("Task:s.val=a=b=c"), ("Task:s.val", "a=b=c"))
        with self.assertRaises(PlcError) as ctx:
            split_var_assignment("no_equals")
        self.assertEqual(ctx.exception.code, "USAGE")
        with self.assertRaises(PlcError) as ctx2:
            split_var_assignment("=123")
        self.assertEqual(ctx2.exception.code, "USAGE")

    def test_render_text_special_formats(self) -> None:
        txt = render_text("var read", {"values": {"x": 10}, "types": {"x": "i32"}})
        self.assertEqual(txt, "x = 10  (i32)")

    def _help_text(self, argv: list[str]) -> str:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            with self.assertRaises(SystemExit) as ctx:
                main([*argv, "--help"])
        self.assertEqual(ctx.exception.code, 0)
        return " ".join(out.getvalue().split())

    def test_cli_help_descriptions_present(self) -> None:
        root_help = self._help_text([])
        self.assertIn("watch", root_help)
        self.assertIn("List, read, watch, or write PLC variables", root_help)

        var_read_help = self._help_text(["var", "read"])
        for opt, kw in (
            ("--watch", "RF + EV=ed"),
            ("--interval", "milliseconds"),
            ("--duration", "seconds"),
            ("--count", "samples"),
        ):
            self.assertIn(opt, var_read_help)
            self.assertIn(kw, var_read_help)

        var_write_help = self._help_text(["var", "write"])
        self.assertIn("--execute", var_write_help)
        self.assertIn("executed=false", var_write_help)

        build_help = self._help_text(["build"])
        for opt, kw in (
            ("--rebuild", "rebuild"),
            ("--ruc", "RUC"),
            ("--sim", "ARsim"),
        ):
            self.assertIn(opt, build_help)
            self.assertIn(kw, build_help)

        logger_help = self._help_text(["logger", "read"])
        for opt, kw in (
            ("--module", "repeatable"),
            ("--level", "severity"),
            ("--count", "entries"),
            ("--redact-paths", "Redact"),
        ):
            self.assertIn(opt, logger_help)
            self.assertIn(kw, logger_help)

        transfer_help = self._help_text(["transfer"])
        self.assertIn("executed=false", transfer_help)

        restart_help = self._help_text(["plc", "restart"])
        self.assertIn("executed=false", restart_help)


if __name__ == "__main__":
    unittest.main()
