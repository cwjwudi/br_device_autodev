"""Unit tests for Stage 11 logger .csvx parser, severity mapping, and sorting."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from br_plc_toolchain.errors import PlcError
from br_plc_toolchain.logger import normalize_severity, parse_csvx, read_logger, redact_path, split_csvx_row
from br_plc_toolchain.project import TargetInfo

SAMPLE_CSVX = """\
Origin="C:\\temp\\$arlogusr.bin" formatVersion="1" Count="3" Version="4128" OffsetUtc="480"

Severity;RecordID;Time;ID;Area;Entered by;Origin;ASCII Data;Binary Data;Logbook;Description
"Info";"1";"2026-12-15T02:11:01.964000";"31280";"0";"ROOT";;"base log; with "quotes" inside";"00";"$arlogusr";""
"Warning";"2";"2026-12-15T02:12:00.000000";"31281";"0";"SYS";;"";;"$arlogsys";"fallback description"
"Error";"3";"2026-12-15T02:13:00.000000";"31282";"0";"APP";;"critical fault";;"$arlogusr";""
"Success";"4";"2026-12-15T02:10:00.000000";"31283";"0";"ROOT";;"boot ok";;"$arlogsys";""
"""


class TestLogger(unittest.TestCase):
    def test_split_csvx_row_with_semicolons_and_quotes(self) -> None:
        row = '"Info";"1";"a;b";"say "hi" now";;"$arlogusr"'
        cols = split_csvx_row(row)
        self.assertEqual(cols, ["Info", "1", "a;b", 'say "hi" now', "", "$arlogusr"])

    def test_parse_csvx_fields_and_fallback(self) -> None:
        warnings: list[str] = []
        entries = parse_csvx(SAMPLE_CSVX, "$arlogusr", warnings)
        self.assertEqual(len(entries), 4)
        self.assertEqual(entries[0]["text"], 'base log; with "quotes" inside')
        self.assertEqual(entries[0]["severity"], "info")
        self.assertEqual(entries[1]["text"], "fallback description")
        self.assertEqual(entries[1]["severity"], "warning")
        self.assertEqual(entries[2]["severity"], "error")
        self.assertEqual(entries[3]["severity"], "info")
        self.assertEqual(warnings, [])

    def test_severity_mapping_and_unknown_warning(self) -> None:
        warnings: list[str] = []
        self.assertEqual(normalize_severity("Information", warnings), "info")
        self.assertEqual(normalize_severity("Fatal", warnings), "error")
        self.assertEqual(normalize_severity("WeirdLevel", warnings), "info")
        self.assertEqual(len(warnings), 1)

    def test_redact_path_variants(self) -> None:
        env = {
            "LOCALAPPDATA": r"C:\Users\alice\AppData\Local",
            "APPDATA": r"C:\Users\alice\AppData\Roaming",
            "USERPROFILE": r"C:\Users\alice",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            # Standard LOCALAPPDATA path (case-insensitive)
            self.assertEqual(
                redact_path(r"c:\users\ALICE\appdata\local\br-plc\logger\stamp\$arlogsys.csvx"),
                r"<LOCALAPPDATA>\br-plc\logger\stamp\$arlogsys.csvx",
            )
            # HOME fallback when outside LOCALAPPDATA
            self.assertEqual(
                redact_path(r"C:\Users\alice\br-plc\logger\stamp\$arlogusr.csvx"),
                r"<HOME>\br-plc\logger\stamp\$arlogusr.csvx",
            )
            # Boundary safety: prefix must not match sibling username
            self.assertEqual(
                redact_path(r"C:\Users\alice_other\secret\job.log"),
                "job.log",
            )
            # Different user's br-plc directory falls back to relative br-plc identifier
            self.assertEqual(
                redact_path(r"C:\Users\bob\AppData\Local\br-plc\pil\abc123\job.log"),
                r"br-plc\pil\abc123\job.log",
            )
            # Arbitrary absolute path falls back to filename only
            self.assertEqual(redact_path(r"D:\private\dir\export.csvx"), "export.csvx")
            # Relative path unchanged
            self.assertEqual(redact_path(r"logs\job.log"), r"logs\job.log")

    def _run_fake_pvitransfer(self, pil_lines: list[str], *, completion: str, write_csvx: bool, log_path: str) -> dict:
        if write_csvx:
            for line in pil_lines:
                if line.startswith("Logger "):
                    # Extract the 4th quoted field (output file path)
                    parts = line.split('"')
                    out_fp = Path(parts[7])
                    out_fp.write_text(SAMPLE_CSVX, encoding="utf-8")
        return {"exit_code": 0 if completion == "success" else 1, "lines": [], "log_path": log_path, "completion": completion}

    def test_read_logger_redacts_paths_by_default_on_success(self) -> None:
        target = TargetInfo(name="arsim", ip="127.0.0.2", role="arsim")
        with tempfile.TemporaryDirectory() as tmp:
            fake_local = Path(tmp) / "fake_user" / "AppData" / "Local"
            fake_log = fake_local / "br-plc" / "pil" / "deadbeef" / "job.log"
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(fake_local), "USERPROFILE": str(Path(tmp) / "fake_user")}):
                with mock.patch(
                    "br_plc_toolchain.logger.pvitransfer.run",
                    side_effect=lambda lines, **_kw: self._run_fake_pvitransfer(
                        list(lines), completion="success", write_csvx=True, log_path=str(fake_log)
                    ),
                ):
                    res = read_logger(target, 6, modules=["$arlogusr"])

                self.assertEqual(res["log"], r"<LOCALAPPDATA>\br-plc\pil\deadbeef\job.log")
                self.assertNotIn("fake_user", res["log"])
                self.assertNotIn(str(fake_local), res["log"])
                mod_file = res["modules"]["$arlogusr"]["file"]
                self.assertTrue(mod_file.startswith("<LOCALAPPDATA>\\br-plc\\logger\\"))
                self.assertTrue(mod_file.endswith(r"\_arlogusr.csvx"))
                self.assertNotIn("fake_user", mod_file)
                self.assertNotIn(str(fake_local), mod_file)
                self.assertEqual(res["modules"]["$arlogusr"]["count"], 4)

    def test_read_logger_no_redact_paths_returns_raw_paths(self) -> None:
        target = TargetInfo(name="arsim", ip="127.0.0.2", role="arsim")
        with tempfile.TemporaryDirectory() as tmp:
            fake_local = Path(tmp) / "fake_user" / "AppData" / "Local"
            fake_log = fake_local / "br-plc" / "pil" / "deadbeef" / "job.log"
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(fake_local), "USERPROFILE": str(Path(tmp) / "fake_user")}):
                with mock.patch(
                    "br_plc_toolchain.logger.pvitransfer.run",
                    side_effect=lambda lines, **_kw: self._run_fake_pvitransfer(
                        list(lines), completion="success", write_csvx=True, log_path=str(fake_log)
                    ),
                ):
                    res = read_logger(target, 6, modules=["$arlogusr"], redact_paths=False)

                self.assertEqual(res["log"], str(fake_log))
                self.assertIn(str(fake_local), res["modules"]["$arlogusr"]["file"])

    def test_read_logger_redacts_paths_on_timeout_and_failure(self) -> None:
        target = TargetInfo(name="arsim", ip="127.0.0.2", role="arsim")
        with tempfile.TemporaryDirectory() as tmp:
            fake_local = Path(tmp) / "fake_user" / "AppData" / "Local"
            fake_log = fake_local / "br-plc" / "pil" / "cafebabe" / "job.log"
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(fake_local), "USERPROFILE": str(Path(tmp) / "fake_user")}):
                with mock.patch(
                    "br_plc_toolchain.logger.pvitransfer.run",
                    side_effect=lambda lines, **_kw: self._run_fake_pvitransfer(
                        list(lines), completion="timeout", write_csvx=False, log_path=str(fake_log)
                    ),
                ):
                    with self.assertRaises(PlcError) as ctx_to:
                        read_logger(target, 6, modules=["$arlogusr"])
                    self.assertEqual(ctx_to.exception.code, "PVITRANSFER_TIMEOUT")
                    self.assertEqual(ctx_to.exception.data["log"], r"<LOCALAPPDATA>\br-plc\pil\cafebabe\job.log")
                    self.assertNotIn("fake_user", ctx_to.exception.data["log"])

                with mock.patch(
                    "br_plc_toolchain.logger.pvitransfer.run",
                    side_effect=lambda lines, **_kw: self._run_fake_pvitransfer(
                        list(lines), completion="failure", write_csvx=False, log_path=str(fake_log)
                    ),
                ):
                    with self.assertRaises(PlcError) as ctx_fail:
                        read_logger(target, 6, modules=["$arlogusr"])
                    self.assertEqual(ctx_fail.exception.code, "PVITRANSFER_FAILED")
                    self.assertEqual(ctx_fail.exception.data["log"], r"<LOCALAPPDATA>\br-plc\pil\cafebabe\job.log")
                    self.assertNotIn("fake_user", ctx_fail.exception.data["log"])

    def test_cli_logger_read_redact_paths_flag(self) -> None:
        from br_plc_toolchain.cli import build_parser

        parser = build_parser()
        ns_default = parser.parse_args(["logger", "read"])
        ns_on = parser.parse_args(["logger", "read", "--redact-paths"])
        ns_off = parser.parse_args(["logger", "read", "--no-redact-paths"])
        self.assertTrue(ns_default.redact_paths)
        self.assertTrue(ns_on.redact_paths)
        self.assertFalse(ns_off.redact_paths)


if __name__ == "__main__":
    unittest.main()
