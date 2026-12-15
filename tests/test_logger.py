"""Unit tests for Stage 11 logger .csvx parser, severity mapping, and sorting."""

from __future__ import annotations

import unittest

from br_plc_toolchain.logger import normalize_severity, parse_csvx, split_csvx_row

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


if __name__ == "__main__":
    unittest.main()
