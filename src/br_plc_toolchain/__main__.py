"""Package entry point for `python -m br_plc_toolchain`."""

from __future__ import annotations

import os
import sys

ARGV_ENV = "BR_PLC_ARGV"


def _split_command_line(raw: str) -> list[str]:
    """Split a raw argument string with the C runtime rules python.exe applies to its own command line.

    CommandLineToArgvW is not used because it treats `""` inside a quoted argument differently.
    """
    args: list[str] = []
    i, n = 0, len(raw)
    while True:
        while i < n and raw[i] in " \t":
            i += 1
        if i >= n:
            return args
        buf: list[str] = []
        quoted = False
        while i < n and (quoted or raw[i] not in " \t"):
            start = i
            while i < n and raw[i] == "\\":
                i += 1
            slashes = i - start
            if i < n and raw[i] == '"':
                # Backslashes escape only in front of a quote: 2k -> k, 2k+1 -> k plus a literal quote.
                buf.append("\\" * (slashes // 2))
                if slashes % 2:
                    buf.append('"')
                elif quoted and raw[i + 1 : i + 2] == '"':
                    buf.append('"')
                    i += 1
                else:
                    quoted = not quoted
                i += 1
            elif slashes:
                buf.append("\\" * slashes)
            else:
                buf.append(raw[i])
                i += 1
        args.append("".join(buf))

def _take_argv() -> list[str]:
    """Return CLI arguments, preferring those handed over by plc-cli.cmd via the environment."""
    # Always remove the variable so that the daemon and other child processes never see it.
    raw = os.environ.pop(ARGV_ENV, None)
    if len(sys.argv) > 1 or raw is None:
        return sys.argv[1:]
    return _split_command_line(raw)


def _run() -> int:
    argv = _take_argv()
    if argv and argv[0] == "__daemon__":
        from br_plc_toolchain.daemon import run_daemon_main

        return run_daemon_main(argv[1:])
    from br_plc_toolchain.cli import main

    return main(argv)


if __name__ == "__main__":
    raise SystemExit(_run())
