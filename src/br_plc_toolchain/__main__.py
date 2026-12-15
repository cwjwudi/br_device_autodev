"""Package entry point for `python -m br_plc_toolchain`."""

from __future__ import annotations

import sys


def _run() -> int:
    if len(sys.argv) >= 2 and sys.argv[1] == "__daemon__":
        from br_plc_toolchain.daemon import run_daemon_main

        return run_daemon_main(sys.argv[2:])
    from br_plc_toolchain.cli import main

    return main(sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(_run())
