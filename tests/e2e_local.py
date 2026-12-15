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
    finally:
        print("[as6] stopping ARsim...")
        run_cli("sim", "stop", "-p", proj, expect_rc=None)
    print(f"[as6] ALL PASSED in {time.monotonic() - t0:.1f}s")


def main() -> int:
    targets = sys.argv[1:] or ["as6"]
    for t in targets:
        if t == "as6":
            run_as6()
        else:
            print(f"Unknown e2e suite: {t}", file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
