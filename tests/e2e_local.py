"""Local end-to-end verification script (requires AS, PVI, ARsim; not discovered by unittest)."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PLC_CLI = str(REPO_ROOT / "plc-cli.cmd")


def run_cli(*args: str, expect_rc: int | None = 0) -> tuple[int, str, str]:
    proc = subprocess.run([PLC_CLI, *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if expect_rc is not None and proc.returncode != expect_rc:
        raise AssertionError(
            f"Command {args} exited {proc.returncode} (expected {expect_rc})\nstdout: {proc.stdout}\nstderr: {proc.stderr}"
        )
    return proc.returncode, proc.stdout, proc.stderr


def run_json(*args: str, expect_rc: int | None = 0) -> dict:
    _, out, _ = run_cli(*args, "--json", expect_rc=expect_rc)
    return json.loads(out)


def run_as6() -> None:
    proj = str(REPO_ROOT / "_AS" / "as6")
    t0 = time.monotonic()
    print("[as6] starting ARsim...")
    run_json("sim", "start", "-p", proj)
    try:
        # 2. plc info
        info = run_json("plc", "info", "-p", proj)
        assert info["ok"] and info["data"]["run_state"] == "RUN", info
        assert "ScaleTest" in info["data"]["tasks"], info
        assert info["data"]["cpu_type"] and info["data"]["ar_version"], info
        print("[as6] plc info OK:", info["data"]["cpu_type"], info["data"]["ar_version"], info["data"]["run_state"])

        # 3. var list
        vlist = run_json("var", "list", "--filter", "g*", "-p", proj)
        assert "gScaleTest" in vlist["data"]["variables"], vlist
        print("[as6] var list OK:", vlist["data"]["variables"])

        # 4. var read struct (15 leaves); wait briefly for cyclic task to start after boot
        vals = {}
        for _ in range(15):
            vread = run_json("var", "read", "gScaleTest", "-p", proj)
            vals = vread["data"]["values"]
            if vals.get("gScaleTest.CycleCount", 0) > 0:
                break
            time.sleep(0.5)
        assert len(vals) == 15, f"expected 15 leaves, got {len(vals)}"
        assert vals["gScaleTest.Parameters.InMax"] == 100.0, vals
        assert vals["gScaleTest.CycleCount"] > 0, vals
        print("[as6] var read gScaleTest OK: 15 leaves, CycleCount=", vals["gScaleTest.CycleCount"])

        # 5. dry-run write
        dry = run_json("var", "write", "gScaleTest.Enable=true", "gScaleTest.Input=50", "-p", proj)
        assert dry["ok"] and dry["data"]["executed"] is False, dry
        chk = run_json("var", "read", "gScaleTest.Enable", "-p", proj)
        assert chk["data"]["values"]["gScaleTest.Enable"] is False, chk
        print("[as6] var write dry-run OK")

        # 6. execute write Enable=true Input=50
        w1 = run_json("var", "write", "gScaleTest.Enable=true", "gScaleTest.Input=50", "--execute", "-p", proj)
        assert all(r["verified"] for r in w1["data"]["results"]), w1
        time.sleep(0.5)
        r1 = run_json("var", "read", "gScaleTest.Active", "gScaleTest.Output", "-p", proj)
        assert r1["data"]["values"]["gScaleTest.Active"] is True, r1
        assert r1["data"]["values"]["gScaleTest.Output"] == 5.0, r1
        print("[as6] var write Input=50 -> Output=5.0 OK")

        # 7. execute write Input=150 -> Output=10.0, Clamped=True
        run_json("var", "write", "gScaleTest.Input=150", "--execute", "-p", proj)
        time.sleep(0.3)
        r2 = run_json("var", "read", "gScaleTest.Output", "gScaleTest.Clamped", "-p", proj)
        assert r2["data"]["values"]["gScaleTest.Output"] == 10.0, r2
        assert r2["data"]["values"]["gScaleTest.Clamped"] is True, r2
        print("[as6] var write Input=150 -> Output=10.0, Clamped=True OK")

        # 8. watch CycleCount 3s
        _, wout, _ = run_cli("var", "read", "gScaleTest.CycleCount", "--watch", "--interval", "100", "--duration", "3", "-p", proj, "--json")
        wlines = [json.loads(line) for line in wout.splitlines() if line.strip()]
        assert len(wlines) >= 11, f"too few watch lines: {len(wlines)}"
        envelope = wlines[-1]
        assert envelope["ok"] is True and envelope["data"]["samples"] >= 10, envelope
        cvals = [row["value"] for row in wlines[:-1]]
        assert all(cvals[i] <= cvals[i + 1] for i in range(len(cvals) - 1)) and cvals[-1] > cvals[0], cvals
        print(f"[as6] watch OK: {len(cvals)} samples ({cvals[0]}..{cvals[-1]})")

        # 9. error cases
        err_struct = run_json("var", "write", "gScaleTest=1", "--execute", "-p", proj, expect_rc=2)
        assert err_struct["error"]["code"] == "STRUCT_WRITE_UNSUPPORTED", err_struct
        err_missing = run_json("var", "read", "NoSuchVar", "-p", proj, expect_rc=1)
        assert "NoSuchVar" in err_missing["data"]["errors"], err_missing
        print("[as6] error cases OK")

        # 10. warm restart
        before_cc = run_json("var", "read", "gScaleTest.CycleCount", "-p", proj)["data"]["values"]["gScaleTest.CycleCount"]
        rst = run_json("plc", "restart", "warm", "--execute", "-p", proj)
        assert rst["ok"] and rst["data"]["after"] == "RUN", rst
        after_cc = run_json("var", "read", "gScaleTest.CycleCount", "-p", proj)["data"]["values"]["gScaleTest.CycleCount"]
        assert after_cc < before_cc, f"CycleCount did not reset: before={before_cc}, after={after_cc}"
        print(f"[as6] warm restart OK (CycleCount {before_cc} -> {after_cc})")

        # 11. transfer dry-run + execute (PC_any on AS6 must not emit CPU mismatch warning)
        tdry = run_json("transfer", "-p", proj)
        assert tdry["ok"] and tdry["data"]["executed"] is False, tdry
        assert not tdry.get("warnings"), f"unexpected warnings on as6 PC_any transfer dry-run: {tdry.get('warnings')}"
        texec = run_json("transfer", "--execute", "-p", proj)
        assert texec["ok"] and texec["data"]["executed"] is True, texec
        assert not texec.get("warnings"), f"unexpected warnings on as6 PC_any transfer execute: {texec.get('warnings')}"
        print("[as6] transfer OK (no CPU mismatch warnings)")
    finally:
        print("[as6] stopping ARsim...")
        run_cli("sim", "stop", "-p", proj, expect_rc=None)
    print(f"[as6] ALL PASSED in {time.monotonic() - t0:.1f}s")


def run_as4() -> None:
    proj = str(REPO_ROOT / "_AS" / "as4")
    t0 = time.monotonic()
    print("[as4] starting ARsim...")
    run_json("sim", "start", "-p", proj)
    try:
        # 1. plc info
        info = run_json("plc", "info", "-p", proj)
        assert info["ok"] and info["data"]["pvi"] == 4, info
        assert info["data"]["run_state"] == "RUN", info
        assert info["data"]["cpu_type"] == "5APC3100.KBU2-000", info
        assert info["data"]["ar_version"] == "J4.93", info
        assert "SmaP11" in info["data"]["tasks"] and "LoadCtrl" in info["data"]["tasks"], info
        print("[as4] plc info OK:", info["data"]["cpu_type"], info["data"]["ar_version"], info["data"]["run_state"])

        # 2. var list
        vlist = run_json("var", "list", "-p", proj)
        assert "gSmaPart11Ctrl" in vlist["data"]["variables"], vlist
        print(f"[as4] var list OK: {vlist['data']['count']} globals")

        # 3. var read struct (gSmaPart11Ctrl with History[0..19], 139 leaves)
        vread = run_json("var", "read", "gSmaPart11Ctrl", "-p", proj)
        vals = vread["data"]["values"]
        assert len(vals) == 139, f"expected 139 leaves, got {len(vals)}"
        assert vals["gSmaPart11Ctrl.Enable"] is True, vals
        assert vals["gSmaPart11Ctrl.AutoAck"] is True, vals
        assert "gSmaPart11Ctrl.History[19].TimestampUtc" in vals, vals
        print(f"[as4] var read gSmaPart11Ctrl OK: {len(vals)} leaves")

        # 4. watch cyclic variable LoadCtrl:uiTick
        _, wout, _ = run_cli(
            "var", "read", "LoadCtrl:uiTick", "--watch", "--interval", "100", "--duration", "3", "-p", proj, "--json"
        )
        wlines = [json.loads(line) for line in wout.splitlines() if line.strip()]
        envelope = wlines[-1]
        assert envelope["ok"] is True and envelope["data"]["samples"] >= 10, envelope
        uvals = [row["value"] for row in wlines[:-1]]
        assert len(set(uvals)) >= 5, f"LoadCtrl:uiTick did not vary enough: {uvals}"
        print(f"[as4] watch LoadCtrl:uiTick OK: {len(uvals)} samples ({len(set(uvals))} distinct)")

        # 5. var write gSmaPart11Ctrl.ExtErrorId (dry-run + execute + restore)
        dry = run_json("var", "write", "gSmaPart11Ctrl.ExtErrorId=42", "-p", proj)
        assert dry["ok"] and dry["data"]["executed"] is False, dry
        w1 = run_json("var", "write", "gSmaPart11Ctrl.ExtErrorId=42", "--execute", "-p", proj)
        assert w1["ok"] and w1["data"]["results"][0]["verified"] is True, w1
        assert w1["data"]["results"][0]["readback"] == 42, w1
        w2 = run_json("var", "write", "gSmaPart11Ctrl.ExtErrorId=0", "--execute", "-p", proj)
        assert w2["ok"] and w2["data"]["results"][0]["verified"] is True, w2
        print("[as4] var write gSmaPart11Ctrl.ExtErrorId OK")

        # 6. logger read
        lg = run_json("logger", "read", "-p", proj, "--count", "10")
        assert lg["ok"] and lg["data"]["total"] > 0, lg
        assert lg["data"]["modules"]["$arlogsys"]["ok"] and lg["data"]["modules"]["$arlogusr"]["ok"], lg
        print(f"[as4] logger read OK: {lg['data']['total']} entries")

        # 7. transfer dry-run + execute + reconnect read
        tdry = run_json("transfer", "-p", proj)
        assert tdry["ok"] and tdry["data"]["executed"] is False, tdry
        texec = run_json("transfer", "--execute", "-p", proj)
        assert texec["ok"] and texec["data"]["executed"] is True, texec
        assert texec["data"]["probe_after"]["cpu_type"] == "5APC3100.KBU2-000", texec
        after_read = run_json("var", "read", "gSmaPart11Ctrl.ExtErrorId", "-p", proj)
        assert after_read["ok"] and after_read["data"]["values"]["gSmaPart11Ctrl.ExtErrorId"] == 0, after_read
        print("[as4] transfer + reconnect read OK")
    finally:
        print("[as4] stopping ARsim...")
        run_cli("sim", "stop", "-p", proj, expect_rc=None)
    print(f"[as4] ALL PASSED in {time.monotonic() - t0:.1f}s")


def run_as410() -> None:
    proj = str(REPO_ROOT / "_AS" / "as410")
    t0 = time.monotonic()
    print("[as410] starting ARsim...")
    run_json("sim", "start", "-p", proj)
    try:
        # 1. plc info (AS 4.10 project, AR B4.91 via PVI 4.12)
        info = run_json("plc", "info", "-p", proj)
        assert info["ok"] and info["data"]["pvi"] == 4, info
        assert info["data"]["ip"] == "127.0.0.4" and info["data"]["role"] == "arsim", info
        assert info["data"]["run_state"] == "RUN", info
        assert info["data"]["cpu_type"] == "1A4000.00", info
        assert info["data"]["ar_version"] == "B4.91", info
        assert "As410Test" in info["data"]["tasks"], info
        print("[as410] plc info OK:", info["data"]["cpu_type"], info["data"]["ar_version"], info["data"]["run_state"])

        # 2. var list (global, task scope, filter)
        assert "gAs410Test" in run_json("var", "list", "-p", proj)["data"]["variables"]
        assert "uiTick" in run_json("var", "list", "As410Test", "-p", proj)["data"]["variables"]
        assert run_json("var", "list", "--filter", "gAs*", "-p", proj)["data"]["variables"] == ["gAs410Test"]
        print("[as410] var list OK")

        # 3. var read struct (9 keys, Arr as a 10-element list); wait for the cyclic task after boot
        vals = {}
        for _ in range(15):
            vals = run_json("var", "read", "gAs410Test", "-p", proj)["data"]["values"]
            if vals.get("gAs410Test.CycleCount", 0) > 0:
                break
            time.sleep(0.5)
        assert len(vals) == 9, f"expected 9 keys, got {len(vals)}"
        assert vals["gAs410Test.Name"] == "init" and vals["gAs410Test.Sub.Level"] == 2, vals
        assert len(vals["gAs410Test.Arr"]) == 10, vals
        assert vals["gAs410Test.CycleCount"] > 0, vals
        later = run_json("var", "read", "gAs410Test.CycleCount", "-p", proj)["data"]["values"]["gAs410Test.CycleCount"]
        assert later > vals["gAs410Test.CycleCount"], (vals["gAs410Test.CycleCount"], later)
        print(f"[as410] var read gAs410Test OK: CycleCount {vals['gAs410Test.CycleCount']} -> {later}")

        err_missing = run_json("var", "read", "gAs410Test.Name", "NoSuchVar", "-p", proj, expect_rc=1)
        assert err_missing["data"]["values"]["gAs410Test.Name"] == "init", err_missing
        assert "NoSuchVar" in err_missing["data"]["errors"], err_missing

        # 4. watch As410Test:uiTick (cycles 0..99)
        _, wout, _ = run_cli(
            "var", "read", "As410Test:uiTick", "--watch", "--interval", "10", "--duration", "3", "-p", proj, "--json"
        )
        wlines = [json.loads(line) for line in wout.splitlines() if line.strip()]
        envelope = wlines[-1]
        assert envelope["ok"] is True and envelope["data"]["samples"] >= 10, envelope
        uvals = [row["value"] for row in wlines[:-1]]
        assert all(0 <= v <= 99 for v in uvals) and len(set(uvals)) >= 5, uvals
        print(f"[as410] watch As410Test:uiTick OK: {len(uvals)} samples ({len(set(uvals))} distinct)")

        # 5. var write: dry-run, execute, string/array, rejections
        dry = run_json("var", "write", "gAs410Test.Enable=true", "gAs410Test.Input=50", "-p", proj)
        assert dry["ok"] and dry["data"]["executed"] is False, dry
        chk = run_json("var", "read", "gAs410Test.Enable", "-p", proj)
        assert chk["data"]["values"]["gAs410Test.Enable"] is False, chk
        w1 = run_json("var", "write", "gAs410Test.Enable=true", "gAs410Test.Input=50", "--execute", "-p", proj)
        assert all(r["verified"] for r in w1["data"]["results"]), w1
        time.sleep(0.5)
        out = run_json("var", "read", "gAs410Test.Output", "-p", proj)["data"]["values"]["gAs410Test.Output"]
        assert out == 5.0, out
        w2 = run_json("var", "write", "gAs410Test.Name=as410", "gAs410Test.Arr[3]=7", "--execute", "-p", proj)
        assert all(r["verified"] for r in w2["data"]["results"]), w2
        err_struct = run_json("var", "write", "gAs410Test.Sub=1", "--execute", "-p", proj, expect_rc=2)
        assert err_struct["error"]["code"] == "STRUCT_WRITE_UNSUPPORTED", err_struct
        err_policy = run_json("var", "write", "As410Test:uiTick=5", "--execute", "-p", proj, expect_rc=3)
        assert err_policy["error"]["code"] == "POLICY_DENIED", err_policy
        print("[as410] var write Input=50 -> Output=5.0, string/array, rejections OK")

        # 6. transfer dry-run + execute + reconnect read (cyclic logic still applied)
        tdry = run_json("transfer", "-p", proj)
        assert tdry["ok"] and tdry["data"]["executed"] is False, tdry
        assert tdry["data"]["package_info"]["ar_version"] == "B4.91", tdry
        assert not tdry.get("warnings"), f"unexpected warnings on as410 PC_any transfer dry-run: {tdry.get('warnings')}"
        texec = run_json("transfer", "--execute", "-p", proj)
        assert texec["ok"] and texec["data"]["executed"] is True, texec
        assert texec["data"]["probe_after"]["ar_version"] == "B4.91", texec
        assert not texec.get("warnings"), f"unexpected warnings on as410 PC_any transfer execute: {texec.get('warnings')}"
        run_json("var", "write", "gAs410Test.Enable=true", "gAs410Test.Input=30", "--execute", "-p", proj)
        time.sleep(0.5)
        out = run_json("var", "read", "gAs410Test.Output", "-p", proj)["data"]["values"]["gAs410Test.Output"]
        assert abs(out - 3.0) < 1e-4, out
        print("[as410] transfer + reconnect read OK")

        restore = run_json(
            "var", "write", "gAs410Test.Enable=false", "gAs410Test.Input=0", "gAs410Test.Output=0",
            "gAs410Test.Name=init", "gAs410Test.Arr[3]=0", "--execute", "-p", proj,
        )
        assert all(r["verified"] for r in restore["data"]["results"]), restore
    finally:
        print("[as410] stopping ARsim...")
        run_cli("sim", "stop", "-p", proj, expect_rc=None)
    print(f"[as410] ALL PASSED in {time.monotonic() - t0:.1f}s")


def _run_sim_matrix_case(name: str, expected_ip: str, expected_cpu: str, expected_ar: str, expected_pvi: int) -> None:
    proj = str(REPO_ROOT / "_AS" / name)
    t0 = time.monotonic()
    print(f"[{name}] building (--sim --ruc)...")
    bld = run_json("build", "--sim", "--ruc", "-p", proj)
    assert bld["ok"], bld
    print(f"[{name}] starting ARsim...")
    run_json("sim", "start", "-p", proj)
    try:
        info = run_json("plc", "info", "-p", proj)
        assert info["ok"] and info["data"]["pvi"] == expected_pvi, info
        assert info["data"]["ip"] == expected_ip and info["data"]["role"] == "arsim", info
        assert info["data"]["run_state"] == "RUN", info
        assert info["data"]["cpu_type"] == expected_cpu, info
        assert info["data"]["ar_version"] == expected_ar, info
        print(f"[{name}] plc info OK: {info['data']['ip']} {info['data']['cpu_type']} {info['data']['ar_version']}")

        tdry = run_json("transfer", "-p", proj)
        assert tdry["ok"] and tdry["data"]["executed"] is False, tdry
        assert not tdry.get("warnings"), f"unexpected warnings on {name} transfer dry-run: {tdry.get('warnings')}"
        texec = run_json("transfer", "--execute", "-p", proj)
        assert texec["ok"] and texec["data"]["executed"] is True, texec
        assert texec["data"]["probe_after"]["cpu_type"] == expected_cpu, texec
        assert not texec.get("warnings"), f"unexpected warnings on {name} transfer execute: {texec.get('warnings')}"
        print(f"[{name}] transfer OK (no warnings)")
    finally:
        print(f"[{name}] stopping ARsim...")
        run_cli("sim", "stop", "-p", proj, expect_rc=None)
    print(f"[{name}] ALL PASSED in {time.monotonic() - t0:.1f}s")


def run_as412_pc() -> None:
    _run_sim_matrix_case("as412_pc", "127.0.0.5", "1A4000.00", "J4.93", 4)


def run_as410_1586() -> None:
    _run_sim_matrix_case("as410_1586", "127.0.0.6", "X20CP1586", "B4.91", 4)


def run_as6_1686() -> None:
    _run_sim_matrix_case("as6_1686", "127.0.0.7", "X20CP1686X", "6.7.8", 6)


def main() -> int:
    suites = {
        "as6": run_as6,
        "as4": run_as4,
        "as410": run_as410,
        "as412_pc": run_as412_pc,
        "as410_1586": run_as410_1586,
        "as6_1686": run_as6_1686,
    }
    raw_targets = sys.argv[1:] or ["as6"]
    targets: list[str] = []
    for t in raw_targets:
        if t == "matrix":
            targets.extend(["as410", "as410_1586", "as412_pc", "as4", "as6", "as6_1686"])
        else:
            targets.append(t)
    for t in targets:
        fn = suites.get(t)
        if fn is None:
            print(f"Unknown e2e suite: {t}", file=sys.stderr)
            return 2
        fn()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
