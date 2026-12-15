"""Unit tests for Stage 8.2 PVI type-string parsing, codec, and struct expansion."""

from __future__ import annotations

import unittest

from br_plc_toolchain.errors import PlcError
from br_plc_toolchain.pvi.types import (
    TypeInfo,
    decode_value,
    encode_value,
    expand_leaves,
    parse_cli_value,
    parse_type_string,
)

REAL_GSCALETEST_EXT = (
    "AT=rwe SC=g AL=4 VT=struct SN=DemoTestCtrl_typ VL=48 VN=1 "
    "{.Enable VT=boolean VL=1 VN=1 VO=0} "
    "{.Update VT=boolean VL=1 VN=1 VO=1} "
    "{.Parameters VT=struct SN=DemoScaleParType VL=20 VN=1 VO=4} "
    "{.Parameters.InMin VT=f32 VL=4 VN=1 VO=0} "
    "{.Parameters.InMax VT=f32 VL=4 VN=1 VO=4} "
    "{.Parameters.OutMin VT=f32 VL=4 VN=1 VO=8} "
    "{.Parameters.OutMax VT=f32 VL=4 VN=1 VO=12} "
    "{.Parameters.ClampEnable VT=boolean VL=1 VN=1 VO=16} "
    "{.Input VT=f32 VL=4 VN=1 VO=24} "
    "{.Active VT=boolean VL=1 VN=1 VO=28} "
    "{.UpdateDone VT=boolean VL=1 VN=1 VO=29} "
    "{.Error VT=boolean VL=1 VN=1 VO=30} "
    "{.StatusID VT=i32 VL=4 VN=1 VO=32} "
    "{.Output VT=f32 VL=4 VN=1 VO=36} "
    "{.Clamped VT=boolean VL=1 VN=1 VO=40} "
    "{.CycleCount VT=u32 VL=4 VN=1 VO=44}"
)
REAL_GSCALETEST_INT = "AT=rw VT=struct VL=39 VN=1"


class TestPviTypes(unittest.TestCase):
    def test_parse_real_gscaletest_and_expand_15_leaves(self) -> None:
        ti = parse_type_string(REAL_GSCALETEST_EXT, REAL_GSCALETEST_INT)
        self.assertEqual(ti.vt, "struct")
        self.assertEqual(ti.vl, 39)
        self.assertEqual(ti.sn, "DemoTestCtrl_typ")
        leaves = expand_leaves("gScaleTest", ti)
        self.assertEqual(len(leaves), 15)
        self.assertIn("gScaleTest.Parameters.InMax", leaves)
        self.assertIn("gScaleTest.CycleCount", leaves)

    def test_scalar_roundtrip_all_vts(self) -> None:
        cases = [
            ("boolean", 1, True),
            ("i8", 1, -42),
            ("i16", 2, -1234),
            ("i32", 4, -100000),
            ("i64", 8, -(2**40)),
            ("u8", 1, 200),
            ("u16", 2, 65000),
            ("u32", 4, 3000000000),
            ("u64", 8, 2**50),
            ("f32", 4, 12.5),
            ("f64", 8, 3.14159265358979),
            ("time", 4, 500),
            ("dt", 4, 1700000000),
            ("date", 4, 1700000000),
            ("tod", 4, 43200000),
            ("string", 16, "hello"),
            ("wstring", 20, "world"),
        ]
        for vt, vl, val in cases:
            ti = TypeInfo(vt=vt, vl=vl, vn=1)
            raw = encode_value(ti, val)
            self.assertEqual(len(raw), vl)
            dec = decode_value(ti, raw)
            self.assertEqual(dec, val, f"roundtrip failed for {vt}")

    def test_array_and_string_bounds(self) -> None:
        arr_ti = TypeInfo(vt="i16", vl=2, vn=3, dims=((0, 2),))
        raw = encode_value(arr_ti, [1, -2, 3])
        self.assertEqual(decode_value(arr_ti, raw), [1, -2, 3])
        with self.assertRaises(PlcError) as ctx:
            encode_value(arr_ti, [1, 2])
        self.assertEqual(ctx.exception.code, "VALUE_INVALID")

        str_ti = TypeInfo(vt="string", vl=4, vn=1)
        self.assertEqual(decode_value(str_ti, encode_value(str_ti, "abc")), "abc")
        with self.assertRaises(PlcError) as ctx2:
            encode_value(str_ti, "abcd")
        self.assertEqual(ctx2.exception.code, "VALUE_INVALID")

        int_ti = TypeInfo(vt="u8", vl=1, vn=1)
        with self.assertRaises(PlcError) as ctx3:
            encode_value(int_ti, 300)
        self.assertEqual(ctx3.exception.code, "VALUE_INVALID")

    def test_struct_write_unsupported(self) -> None:
        ti = parse_type_string(REAL_GSCALETEST_EXT)
        with self.assertRaises(PlcError) as ctx:
            encode_value(ti, 1)
        self.assertEqual(ctx.exception.code, "STRUCT_WRITE_UNSUPPORTED")
        self.assertEqual(ctx.exception.exit_code, 2)

    def test_expand_struct_array_and_limit(self) -> None:
        ext = "VT=struct VL=16 VN=2 VS=a,0,1 {.Sub VT=struct VL=8 VN=2 VS=a,1,2} {.Sub.Val VT=i32 VL=4 VN=1}"
        ti = parse_type_string(ext)
        leaves = expand_leaves("gArr", ti)
        self.assertEqual(
            leaves,
            ["gArr[0].Sub[1].Val", "gArr[0].Sub[2].Val", "gArr[1].Sub[1].Val", "gArr[1].Sub[2].Val"],
        )

        big_ext = "VT=struct VL=4 VN=300 VS=a,0,299 {.X VT=i32 VL=4 VN=1}"
        big_ti = parse_type_string(big_ext)
        with self.assertRaises(PlcError) as ctx:
            expand_leaves("gBig", big_ti)
        self.assertEqual(ctx.exception.code, "USAGE")

    def test_parse_cli_value(self) -> None:
        self.assertIs(parse_cli_value("true"), True)
        self.assertEqual(parse_cli_value("50"), 50)
        self.assertEqual(parse_cli_value("[1,2]"), [1, 2])
        self.assertEqual(parse_cli_value("raw_text"), "raw_text")


if __name__ == "__main__":
    unittest.main()
