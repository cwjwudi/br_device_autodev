"""Reference closed-loop regression template built on PviClient + ScenarioRunner.

Run with the toolchain virtual environment:
    C:\\path\\to\\br_device_autodev\\.venv\\Scripts\\python.exe docs\\examples\\scenario_regression_template.py
"""

from __future__ import annotations

import argparse
import sys

from br_plc_toolchain import PviClient, ScenarioRunner


def main() -> int:
    parser = argparse.ArgumentParser(description="Closed-loop PLC scenario regression template")
    parser.add_argument("--project", required=True, help="Path to the AS project directory or .apj")
    parser.add_argument("--target", default="arsim", help="Target name from br-auto-dev.json")
    parser.add_argument("--report-dir", default="var/scenarios", help="Directory for JSON + Markdown reports")
    args = parser.parse_args()

    with PviClient.from_project(args.project, target=args.target) as plc:
        runner = ScenarioRunner(
            plc,
            name="example_state_machine_regression",
            report_dir=args.report_dir,
            trace_variables=["Main:eState", "Main:bReady"],
            trace_interval_ms=20,
            auto_logger_on_fail=True,
            auto_restore=True,
        )
        with runner.run() as ctx:
            # Register custom cleanup if not already covered by br-auto-dev.json pvi.restore_writes
            ctx.on_cleanup(lambda: plc.write("Main:bStart", False, execute=True), name="reset_bStart")

            ctx.step("trigger_start", lambda: plc.write("Main:bStart", True, execute=True))
            ctx.assert_eventually("Main:eState", lambda v: v == 3, timeout_s=10.0)
            ctx.step("stop_cycle", lambda: plc.write("Main:bStart", False, execute=True))
            ctx.assert_eventually("Main:eState", lambda v: v == 0, timeout_s=5.0)

        assert runner.last_report is not None
        print(f"Scenario PASS: {runner.last_report['markdown_report_path']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
