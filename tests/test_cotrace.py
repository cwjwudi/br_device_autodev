"""Unit tests for Stage 12 CoTrace extension CSV parser and JSONL output."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from br_plc_toolchain.ext.cotrace import parse_cotrace_csv

SAMPLE_CSV = """\
EpochTimestamp,SiosTimeUsec,RelativeTime,gScaleTest.Input,gScaleTest.Output
1765780000,1000,0.000,0.0,0.0
1765780000,2000,0.001,50.0,5.0
1765780000,3000,0.002,100.0,10.0
"""


class TestCoTrace(unittest.TestCase):
    def test_parse_csv_and_jsonl_output(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            csv_file = root / "trace.csv"
            jsonl_file = root / "trace.jsonl"
            csv_file.write_text(SAMPLE_CSV, encoding="utf-8")

            res = parse_cotrace_csv(csv_file, jsonl_out=jsonl_file)
            self.assertEqual(res["samples"], 3)
            self.assertAlmostEqual(res["duration_s"], 0.002)
            self.assertEqual(res["channels"]["gScaleTest.Input"]["max"], 100.0)
            self.assertEqual(res["channels"]["gScaleTest.Output"]["mean"], 5.0)
            self.assertTrue(jsonl_file.is_file())

            rows = [json.loads(line) for line in jsonl_file.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[1]["t"], 0.001)
            self.assertEqual(rows[1]["values"]["gScaleTest.Output"], 5.0)


if __name__ == "__main__":
    unittest.main()
